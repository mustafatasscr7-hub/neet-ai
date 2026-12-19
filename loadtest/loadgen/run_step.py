"""Runs one concurrency step of the local load test against the already-running patched
server (see harness/boot.py) and the already-running fakes. Simulates realistic students:
70% mostly-idle (a lightweight read every 20-40s), 30% active (back-to-back /chat with ~15s
think time), 10% of chat turns NCERT-heavy, occasional /pyq-browse calls. Samples the server
process's CPU/RSS and pings /health as an event-loop-responsiveness proxy throughout.

Usage: python run_step.py --concurrency 100 --duration 120 --ramp 10 --base-url http://127.0.0.1:8000
       --pid 27696 --label step100 --out results/step100.json
"""
import argparse
import asyncio
import json
import random
import statistics
import time
import uuid

import httpx
import psutil


NCERT_QUESTIONS = [
    "Explain the mechanism of human blood circulation and the role of the SA node in the cardiac cycle.",
    "Describe the process of double fertilisation in angiosperms and its significance.",
    "Explain Mendel's law of segregation with a suitable example.",
    "What is the mechanism of oxidative phosphorylation in the electron transport chain?",
    "Explain the structure and function of the nephron in human excretion.",
]
SHORT_QUESTIONS = [
    "What is Newton's second law of motion?",
    "Define molarity and molality with examples.",
    "What is the difference between mitosis and meiosis?",
    "State Ohm's law.",
    "What is the IUPAC name of CH3-CH2-OH?",
]


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    k = max(0, min(len(values) - 1, int(round(p / 100 * (len(values) - 1)))))
    return values[k]


class Metrics:
    def __init__(self):
        self.chat_ttfb_ms = []
        self.read_ms = []
        self.pyq_ms = []
        self.health_ms = []
        self.errors = {}  # "endpoint:type" -> count
        self.status_counts = {}  # "endpoint:status" -> count
        self.requests = {"chat": 0, "read": 0, "pyq": 0}

    def record_error(self, endpoint, kind):
        key = f"{endpoint}:{kind}"
        self.errors[key] = self.errors.get(key, 0) + 1

    def record_status(self, endpoint, status):
        key = f"{endpoint}:{status}"
        self.status_counts[key] = self.status_counts.get(key, 0) + 1


def identity_for(i):
    token = f"testtoken-{i}"
    device_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, token))
    ip = f"10.{(i >> 16) & 255}.{(i >> 8) & 255}.{i & 255}"
    return token, device_id, ip


async def do_chat(client, base_url, token, device_id, ip, metrics: Metrics, ncert_heavy: bool):
    text = random.choice(NCERT_QUESTIONS if ncert_heavy else SHORT_QUESTIONS)
    headers = {"Authorization": f"Bearer {token}", "X-Device-Id": device_id, "X-Real-IP": ip}
    t0 = time.perf_counter()
    metrics.requests["chat"] += 1
    try:
        async with client.stream("POST", f"{base_url}/chat", json={"text": text}, headers=headers) as resp:
            first_byte = None
            async for chunk in resp.aiter_bytes():
                if first_byte is None:
                    first_byte = time.perf_counter()
            metrics.record_status("chat", resp.status_code)
            if resp.status_code >= 400:
                metrics.record_error("chat", f"http_{resp.status_code}")
                return
            if first_byte is not None:
                metrics.chat_ttfb_ms.append((first_byte - t0) * 1000)
    except httpx.TimeoutException:
        metrics.record_error("chat", "timeout")
    except Exception as e:
        metrics.record_error("chat", type(e).__name__)


async def do_read(client, base_url, token, device_id, ip, metrics: Metrics):
    endpoint = random.choice(["/me/settings", "/chats/sync"])
    headers = {"Authorization": f"Bearer {token}", "X-Device-Id": device_id, "X-Real-IP": ip}
    t0 = time.perf_counter()
    metrics.requests["read"] += 1
    try:
        resp = await client.get(f"{base_url}{endpoint}", headers=headers)
        metrics.record_status("read", resp.status_code)
        if resp.status_code >= 400:
            metrics.record_error("read", f"http_{resp.status_code}")
            return
        metrics.read_ms.append((time.perf_counter() - t0) * 1000)
    except httpx.TimeoutException:
        metrics.record_error("read", "timeout")
    except Exception as e:
        metrics.record_error("read", type(e).__name__)


async def do_pyq_browse(client, base_url, token, device_id, ip, metrics: Metrics):
    headers = {"X-Device-Id": device_id, "X-Real-IP": ip}
    subject, chapter = random.choice([("Biology", "Human Reproduction"), ("Physics", "Laws of Motion"),
                                       ("Chemistry", "Chemical Bonding")])
    t0 = time.perf_counter()
    metrics.requests["pyq"] += 1
    try:
        resp = await client.get(f"{base_url}/pyq-browse", params={"subject": subject, "chapter": chapter},
                                 headers=headers)
        metrics.record_status("pyq", resp.status_code)
        if resp.status_code >= 400:
            metrics.record_error("pyq", f"http_{resp.status_code}")
            return
        metrics.pyq_ms.append((time.perf_counter() - t0) * 1000)
    except httpx.TimeoutException:
        metrics.record_error("pyq", "timeout")
    except Exception as e:
        metrics.record_error("pyq", type(e).__name__)


async def interruptible_sleep(duration, deadline):
    """Sleeps `duration` seconds, but never past `deadline` and never in one long uninterruptible
    chunk -- bounds how far a step's wall-clock run can overshoot its nominal end once all
    students' sleeps are accounted for."""
    end = time.monotonic() + duration
    while True:
        now = time.monotonic()
        remaining = min(end, deadline) - now
        if remaining <= 0:
            return
        await asyncio.sleep(min(2.0, remaining))


async def student(i, active, client, base_url, metrics: Metrics, deadline, start_delay):
    await interruptible_sleep(start_delay, deadline + start_delay)
    token, device_id, ip = identity_for(i)
    while time.monotonic() < deadline:
        if active:
            if random.random() < 0.10:
                await do_pyq_browse(client, base_url, token, device_id, ip, metrics)
            ncert_heavy = random.random() < 0.10
            await do_chat(client, base_url, token, device_id, ip, metrics, ncert_heavy)
            await interruptible_sleep(max(0.0, random.gauss(15, 2)), deadline)
        else:
            await interruptible_sleep(random.uniform(20, 40), deadline)
            if time.monotonic() >= deadline:
                break
            await do_read(client, base_url, token, device_id, ip, metrics)


async def health_prober(base_url, metrics: Metrics, deadline, client):
    while time.monotonic() < deadline:
        t0 = time.perf_counter()
        try:
            resp = await client.get(f"{base_url}/health", timeout=5)
            if resp.status_code == 200:
                metrics.health_ms.append((time.perf_counter() - t0) * 1000)
        except Exception:
            pass
        await asyncio.sleep(0.2)


def collect_process_tree(pid):
    try:
        root = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return []
    procs = [root]
    try:
        procs += root.children(recursive=True)
    except psutil.NoSuchProcess:
        pass
    return procs


async def resource_sampler(pid, samples: list, deadline):
    # psutil's cpu_percent(None) measures the delta since the LAST call on that *same* Process
    # object -- a fresh object always reports 0.0 on its first read. Process objects are kept
    # across ticks (not recreated) so later reads give real deltas; only brand-new pids (a
    # just-spawned worker) get primed with a throwaway first call.
    tracked = {}

    def refresh():
        for p in collect_process_tree(pid):
            if p.pid not in tracked:
                tracked[p.pid] = p
                try:
                    p.cpu_percent(None)
                except Exception:
                    pass
        for dead_pid in [k for k, proc in tracked.items() if not proc.is_running()]:
            tracked.pop(dead_pid, None)

    refresh()
    while time.monotonic() < deadline:
        await asyncio.sleep(1.0)
        refresh()
        total_cpu = 0.0
        total_rss = 0
        alive = 0
        for p in list(tracked.values()):
            try:
                total_cpu += p.cpu_percent(None)
                total_rss += p.memory_info().rss
                alive += 1
            except Exception:
                continue
        samples.append({"t": time.monotonic(), "cpu_percent": total_cpu, "rss_mb": total_rss / (1024 * 1024),
                         "process_count": alive})


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, required=True)
    ap.add_argument("--duration", type=float, default=120.0)
    ap.add_argument("--ramp", type=float, default=10.0)
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--read-timeout", type=float, default=30.0)
    args = ap.parse_args()

    limits = httpx.Limits(max_connections=args.concurrency + 200, max_keepalive_connections=args.concurrency + 200)
    timeout = httpx.Timeout(connect=5, read=args.read_timeout, write=10, pool=30)
    metrics = Metrics()
    resource_samples = []

    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
        deadline = time.monotonic() + args.ramp + args.duration
        tasks = []
        for i in range(args.concurrency):
            active = (i % 10) < 3  # 30% active, 70% idle
            start_delay = (i / max(1, args.concurrency)) * args.ramp
            tasks.append(asyncio.create_task(student(i, active, client, args.base_url, metrics, deadline, start_delay)))
        prober_client = httpx.AsyncClient(timeout=httpx.Timeout(5))
        tasks.append(asyncio.create_task(health_prober(args.base_url, metrics, deadline, prober_client)))
        tasks.append(asyncio.create_task(resource_sampler(args.pid, resource_samples, deadline)))

        t_start = time.monotonic()
        await asyncio.gather(*tasks, return_exceptions=True)
        await prober_client.aclose()
        wall = time.monotonic() - t_start

    total_requests = sum(metrics.requests.values())
    total_errors = sum(metrics.errors.values())
    result = {
        "label": args.label,
        "concurrency": args.concurrency,
        "duration_s": args.duration,
        "ramp_s": args.ramp,
        "wall_s": wall,
        "requests": metrics.requests,
        "total_requests": total_requests,
        "total_errors": total_errors,
        "error_rate_pct": (100.0 * total_errors / total_requests) if total_requests else 0.0,
        "errors_by_type": metrics.errors,
        "status_counts": metrics.status_counts,
        "chat_ttfb_ms": {
            "p50": pct(metrics.chat_ttfb_ms, 50), "p95": pct(metrics.chat_ttfb_ms, 95),
            "p99": pct(metrics.chat_ttfb_ms, 99), "n": len(metrics.chat_ttfb_ms),
            "mean": statistics.fmean(metrics.chat_ttfb_ms) if metrics.chat_ttfb_ms else None,
        },
        "read_ms": {
            "p50": pct(metrics.read_ms, 50), "p95": pct(metrics.read_ms, 95), "p99": pct(metrics.read_ms, 99),
            "n": len(metrics.read_ms),
        },
        "pyq_ms": {
            "p50": pct(metrics.pyq_ms, 50), "p95": pct(metrics.pyq_ms, 95), "n": len(metrics.pyq_ms),
        },
        "health_ping_ms": {
            "p50": pct(metrics.health_ms, 50), "p95": pct(metrics.health_ms, 95), "p99": pct(metrics.health_ms, 99),
            "n": len(metrics.health_ms),
        },
        "resource": {
            "cpu_percent_mean": statistics.fmean([s["cpu_percent"] for s in resource_samples]) if resource_samples else None,
            "cpu_percent_max": max((s["cpu_percent"] for s in resource_samples), default=None),
            "rss_mb_mean": statistics.fmean([s["rss_mb"] for s in resource_samples]) if resource_samples else None,
            "rss_mb_max": max((s["rss_mb"] for s in resource_samples), default=None),
            "process_count_max": max((s["process_count"] for s in resource_samples), default=None),
            "samples_n": len(resource_samples),
        },
    }
    with open(args.out, "w") as f:
        json.dump(result, f, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k not in ("errors_by_type", "status_counts")}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
