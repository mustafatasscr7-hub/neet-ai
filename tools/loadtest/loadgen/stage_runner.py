"""Runs one concurrency stage: `concurrency` simultaneous, continuously-refilled /chat streams
against the already-running patched server + fakes. Each of the `concurrency` slots holds one
/chat request open at a time; the instant it completes (success or failure), that same slot
immediately starts another -- so the server sees a sustained `concurrency` simultaneous streams
for the whole stage, not `concurrency` one-shot requests. Slots start staggered across `ramp_s`
seconds; the stage then holds for `hold_s` more seconds past the end of ramp-up, per the test
plan (25/100/250/500/1000 streams, 60s held after ramp-up). Stops early, before `hold_s` elapses,
if the running error rate passes `error_abort_pct` (checked only once a minimum sample of
requests has completed, so one unlucky early failure can't trip it)."""
import asyncio
import random
import statistics
import time

import httpx

from . import identities, payloads

MIN_SAMPLE_FOR_ABORT = 20


def _pct(values, p):
    if not values:
        return None
    values = sorted(values)
    k = max(0, min(len(values) - 1, int(round(p / 100 * (len(values) - 1)))))
    return values[k]


class _StageMetrics:
    """Mutated only between `await` points (plain dict/list writes, no I/O in between) by tasks
    cooperatively scheduled on one event loop -- there is no actual race to guard against, so
    this deliberately has no lock. A lock here would be pure per-request overhead with nothing to
    protect, which matters at the concurrencies this harness runs (see README's note on the
    generator's own CPU use)."""
    def __init__(self):
        self.ttfb_ms = []
        self.total_ms = []
        self.status_counts = {}
        self.error_counts = {}
        self.completed = 0

    def record_success(self, status, ttfb_ms, total_ms):
        self.completed += 1
        self.status_counts[status] = self.status_counts.get(status, 0) + 1
        if status < 400:
            self.ttfb_ms.append(ttfb_ms)
            self.total_ms.append(total_ms)

    def record_error(self, kind):
        self.completed += 1
        self.error_counts[kind] = self.error_counts.get(kind, 0) + 1

    def error_count(self):
        return sum(self.error_counts.values()) + sum(c for s, c in self.status_counts.items() if s >= 400)

    def error_rate_pct(self):
        total = self.completed
        if total < MIN_SAMPLE_FOR_ABORT:
            return 0.0
        return 100.0 * self.error_count() / total


async def _one_request(client, base_url, stage_label, slot, rng, metrics):
    # No per-request `timeout=` override -- the client's own default (set once in run_stage) is
    # already what's wanted; building a fresh httpx.Timeout object on every one of the thousands
    # of requests a stage sends is pure avoidable overhead on the generator's own hot path.
    kind = payloads.pick_kind(rng)
    body = payloads.build_body(kind, rng)
    headers = identities.headers_for(stage_label, slot)
    headers["X-Request-Id"] = f"{stage_label}-{slot}-{rng.random():.9f}"
    t0 = time.perf_counter()
    try:
        async with client.stream("POST", f"{base_url}/chat", json=body, headers=headers) as resp:
            first_byte = None
            async for chunk in resp.aiter_bytes():
                if first_byte is None and chunk:
                    first_byte = time.perf_counter()
            total = time.perf_counter() - t0
            ttfb = (first_byte - t0) if first_byte is not None else total
            metrics.record_success(resp.status_code, ttfb * 1000.0, total * 1000.0)
    except httpx.TimeoutException:
        metrics.record_error("timeout")
    except Exception as e:
        metrics.record_error(type(e).__name__)


async def _slot_loop(client, base_url, stage_label, slot, metrics, deadline, start_delay, stop_event):
    if start_delay > 0:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=start_delay)
            return  # stopped before this slot even started
        except asyncio.TimeoutError:
            pass
    rng = random.Random(f"{stage_label}:{slot}")
    while time.monotonic() < deadline and not stop_event.is_set():
        await _one_request(client, base_url, stage_label, slot, rng, metrics)


async def _abort_watcher(metrics: _StageMetrics, error_abort_pct: float, stop_event: asyncio.Event, deadline: float):
    while time.monotonic() < deadline and not stop_event.is_set():
        await asyncio.sleep(1.0)
        if metrics.error_rate_pct() > error_abort_pct:
            stop_event.set()
            return


async def run_stage(base_url: str, concurrency: int, ramp_s: float, hold_s: float, stage_label: str,
                     error_abort_pct: float = 20.0, read_timeout: float = 40.0) -> dict:
    limits = httpx.Limits(max_connections=concurrency + 100, max_keepalive_connections=concurrency + 100)
    timeout = httpx.Timeout(connect=10, read=read_timeout, write=30, pool=30)
    metrics = _StageMetrics()
    stop_event = asyncio.Event()

    t_start = time.monotonic()
    deadline = t_start + ramp_s + hold_s

    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
        tasks = []
        for slot in range(concurrency):
            start_delay = (slot / max(1, concurrency)) * ramp_s
            tasks.append(asyncio.create_task(
                _slot_loop(client, base_url, stage_label, slot, metrics, deadline, start_delay, stop_event)
            ))
        tasks.append(asyncio.create_task(_abort_watcher(metrics, error_abort_pct, stop_event, deadline)))
        await asyncio.gather(*tasks, return_exceptions=True)
    wall_s = time.monotonic() - t_start

    total = metrics.completed
    errors = metrics.error_count()
    return {
        "label": stage_label,
        "concurrency": concurrency,
        "ramp_s": ramp_s,
        "hold_s": hold_s,
        "wall_s": wall_s,
        "aborted_early": stop_event.is_set() and wall_s < (ramp_s + hold_s - 1),
        "total_requests": total,
        "total_errors": errors,
        "error_rate_pct": (100.0 * errors / total) if total else 0.0,
        "status_counts": metrics.status_counts,
        "error_counts": metrics.error_counts,
        "ttfb_ms": {
            "p50": _pct(metrics.ttfb_ms, 50), "p95": _pct(metrics.ttfb_ms, 95), "p99": _pct(metrics.ttfb_ms, 99),
            "mean": statistics.fmean(metrics.ttfb_ms) if metrics.ttfb_ms else None, "n": len(metrics.ttfb_ms),
        },
        "total_ms": {
            "p50": _pct(metrics.total_ms, 50), "p95": _pct(metrics.total_ms, 95), "p99": _pct(metrics.total_ms, 99),
            "mean": statistics.fmean(metrics.total_ms) if metrics.total_ms else None, "n": len(metrics.total_ms),
        },
    }
