"""Top-level driver for the local /chat load test. Starts the two local fakes (Supabase,
LLM/embeddings), then for each worker count, starts the real server.py (via app.py, patched) and
runs the concurrency stages against it, sampling the server process tree's CPU/RSS throughout and
collecting per-stage latency/error metrics from loadgen/stage_runner.py. Writes one JSON file per
run to results/, plus a combined summary. Never touches the real network beyond localhost.

See README.md for exact invocation examples. Must be run with the worktree root on sys.path as a
package root, e.g.:
    python -m tools.loadtest.orchestrate --workers 1,2 --concurrency 25,100,250,500,1000
from the worktree root, with that root's venv active (or its python.exe given explicitly).
"""
import argparse
import asyncio
import json
import os
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil

_HERE = Path(__file__).resolve().parent          # tools/loadtest
_ROOT = _HERE.parent.parent                       # worktree root, where server.py lives
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from loadgen import stage_runner  # noqa: E402

RESULTS_DIR = _HERE / "results"
LOOP_LOG_DIR = RESULTS_DIR / "loop_lag"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _start_subprocess(args, cwd, env, log_path):
    log_f = open(log_path, "w", encoding="utf-8")
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(args, cwd=cwd, env=env, stdout=log_f, stderr=subprocess.STDOUT,
                             creationflags=creationflags)
    return proc, log_f


def _kill_tree(pid: int):
    try:
        root = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    procs = []
    try:
        procs = root.children(recursive=True)
    except psutil.NoSuchProcess:
        pass
    procs.append(root)
    for p in procs:
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(procs, timeout=5)
    for p in alive:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


async def _wait_ok(url: str, timeout_s: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient() as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get(url, timeout=3)
                if r.status_code < 500:
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.5)
    return False


def _collect_tree(pid: int):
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


def _rss_mb(pid: int) -> float:
    total = 0
    for p in _collect_tree(pid):
        try:
            total += p.memory_info().rss
        except Exception:
            pass
    return total / (1024 * 1024)


async def _resource_sampler(pid: int, samples: list, stop_event: asyncio.Event):
    tracked = {}

    def refresh():
        for p in _collect_tree(pid):
            if p.pid not in tracked:
                tracked[p.pid] = p
                try:
                    p.cpu_percent(None)  # primes the delta counter
                except Exception:
                    pass
        for dead in [k for k, p in tracked.items() if not p.is_running()]:
            tracked.pop(dead, None)

    refresh()
    while not stop_event.is_set():
        await asyncio.sleep(1.0)
        refresh()
        cpu_total, rss_total, alive = 0.0, 0, 0
        for p in list(tracked.values()):
            try:
                cpu_total += p.cpu_percent(None)
                rss_total += p.memory_info().rss
                alive += 1
            except Exception:
                continue
        samples.append({"cpu_percent": cpu_total, "rss_mb": rss_total / (1024 * 1024), "process_count": alive})


async def _run_worker_count(workers: int, concurrency_stages, ramp_fn, hold_s, error_abort_pct,
                             fake_supabase_url, fake_llm_url, failure_rate, port, generator_pid):
    env = {**os.environ}
    env["FAKE_SUPABASE_URL"] = fake_supabase_url
    env["FAKE_LLM_URL"] = fake_llm_url
    env["LOADTEST_FAILURE_RATE"] = str(failure_rate)
    env["LOADTEST_LOOP_LOG_DIR"] = str(LOOP_LOG_DIR / f"w{workers}")
    os.makedirs(env["LOADTEST_LOOP_LOG_DIR"], exist_ok=True)

    args = [sys.executable, "-m", "uvicorn", "tools.loadtest.app:app", "--host", "127.0.0.1",
             "--port", str(port), "--log-level", "warning"]
    if workers > 1:
        args += ["--workers", str(workers)]
    proc, log_f = _start_subprocess(args, cwd=str(_ROOT), env=env, log_path=RESULTS_DIR / f"server_w{workers}.log")
    base_url = f"http://127.0.0.1:{port}"

    try:
        ok = await _wait_ok(f"{base_url}/health", timeout_s=60.0)
        if not ok:
            raise RuntimeError(f"server with --workers {workers} never became healthy -- see server_w{workers}.log")
        await asyncio.sleep(3.0)  # let all worker processes finish settling before baseline RSS
        baseline_rss_mb = _rss_mb(proc.pid)

        stage_results = []
        for concurrency in concurrency_stages:
            ramp_s = ramp_fn(concurrency)
            label = f"w{workers}_c{concurrency}"
            print(f"[{label}] starting: concurrency={concurrency} ramp={ramp_s}s hold={hold_s}s", flush=True)
            rss_before_mb = _rss_mb(proc.pid)
            samples = []
            gen_samples = []
            stop_sampler = asyncio.Event()
            sampler_task = asyncio.create_task(_resource_sampler(proc.pid, samples, stop_sampler))
            gen_sampler_task = asyncio.create_task(_resource_sampler(generator_pid, gen_samples, stop_sampler))
            result = await stage_runner.run_stage(base_url, concurrency, ramp_s, hold_s, label,
                                                    error_abort_pct=error_abort_pct)
            stop_sampler.set()
            await sampler_task
            await gen_sampler_task
            rss_after_mb = _rss_mb(proc.pid)
            result["workers"] = workers
            result["rss_baseline_idle_mb"] = baseline_rss_mb
            result["rss_before_mb"] = rss_before_mb
            result["rss_during_mb_mean"] = statistics.fmean([s["rss_mb"] for s in samples]) if samples else None
            result["rss_during_mb_max"] = max((s["rss_mb"] for s in samples), default=None)
            result["rss_after_mb"] = rss_after_mb
            result["cpu_percent_mean"] = statistics.fmean([s["cpu_percent"] for s in samples]) if samples else None
            result["cpu_percent_max"] = max((s["cpu_percent"] for s in samples), default=None)
            delta_rss = (result["rss_during_mb_max"] - baseline_rss_mb) if result["rss_during_mb_max"] is not None else None
            result["mb_per_open_stream"] = (delta_rss / concurrency) if (delta_rss is not None and concurrency) else None
            # Generator's OWN resource use (this orchestrator process, running the httpx load
            # generator) -- separate from the server-under-test's own samples above, so a
            # generator that's itself CPU-bound at high concurrency doesn't get silently
            # misread as the server being the bottleneck. >90% sustained on this single-process
            # asyncio generator means it's pegging one logical core with no idle time left.
            result["generator_cpu_percent_mean"] = statistics.fmean([s["cpu_percent"] for s in gen_samples]) if gen_samples else None
            result["generator_cpu_percent_max"] = max((s["cpu_percent"] for s in gen_samples), default=None)
            result["generator_rss_mb_max"] = max((s["rss_mb"] for s in gen_samples), default=None)
            # Based on the MEAN across the stage, not a momentary max spike (a brief blip above
            # 90% doesn't mean the generator was the sustained constraint for the whole stage).
            result["generator_likely_bottleneck"] = bool(result["generator_cpu_percent_mean"] and result["generator_cpu_percent_mean"] > 80)
            print(f"[{label}] done: requests={result['total_requests']} errors={result['total_errors']} "
                  f"({result['error_rate_pct']:.1f}%) ttfb_p95={result['ttfb_ms']['p95']} "
                  f"total_p95={result['total_ms']['p95']} cpu%={result['cpu_percent_mean']} "
                  f"rss_mb={result['rss_during_mb_max']} gen_cpu%={result['generator_cpu_percent_mean']}", flush=True)
            with open(RESULTS_DIR / f"{label}.json", "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            stage_results.append(result)
            if result["aborted_early"] or result["error_rate_pct"] > error_abort_pct:
                print(f"[{label}] error rate exceeded {error_abort_pct}% -- stopping escalation for workers={workers}", flush=True)
                break
        return stage_results
    finally:
        loop_summary = _summarize_loop_logs(Path(env["LOADTEST_LOOP_LOG_DIR"]))
        with open(RESULTS_DIR / f"loop_summary_w{workers}.json", "w", encoding="utf-8") as f:
            json.dump(loop_summary, f, indent=2)
        print(f"[workers={workers}] loop lag: {loop_summary['slow_callback_count']} slow-callback warnings, "
              f"{loop_summary['heartbeat_lag_count']} heartbeat-lag warnings", flush=True)
        _kill_tree(proc.pid)
        log_f.close()


def _summarize_loop_logs(log_dir: Path, max_examples: int = 8) -> dict:
    """Parses every worker's loop_<pid>.log for this worker-count run: counts asyncio
    slow-callback warnings and heartbeat-lag warnings, and keeps a few distinct example lines
    (asyncio's own warning includes a repr of the offending Handle/Task, which in debug mode
    includes where it was created -- usually enough to name a file:line)."""
    slow_callback_count = 0
    heartbeat_count = 0
    examples = []
    if not log_dir.exists():
        return {"slow_callback_count": 0, "heartbeat_lag_count": 0, "examples": []}
    for log_file in sorted(log_dir.glob("loop_*.log")):
        try:
            text = log_file.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for line in text.splitlines():
            if not line.strip():
                continue
            if "heartbeat lag" in line:
                heartbeat_count += 1
            elif "asyncio" in line and ("Executing" in line or "took" in line):
                slow_callback_count += 1
            else:
                continue
            if len(examples) < max_examples and line not in examples:
                examples.append(line.strip())
    return {"slow_callback_count": slow_callback_count, "heartbeat_lag_count": heartbeat_count, "examples": examples}


def _parse_int_list(s: str):
    return [int(x) for x in s.split(",") if x.strip()]


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", default="1,2")
    ap.add_argument("--concurrency", default="25,100,250,500,1000")
    ap.add_argument("--hold-s", type=float, default=60.0)
    ap.add_argument("--error-abort-pct", type=float, default=20.0)
    ap.add_argument("--failure-rate", type=float, default=0.0)
    ap.add_argument("--server-port", type=int, default=0)
    args = ap.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    LOOP_LOG_DIR.mkdir(parents=True, exist_ok=True)

    worker_counts = _parse_int_list(args.workers)
    concurrency_stages = _parse_int_list(args.concurrency)
    ramp_fn = lambda c: max(5.0, c / 50.0)

    supabase_port = _free_port()
    llm_port = _free_port()
    fake_supabase_url = f"http://127.0.0.1:{supabase_port}"
    fake_llm_url = f"http://127.0.0.1:{llm_port}"

    supabase_proc, supabase_log = _start_subprocess(
        [sys.executable, "-m", "uvicorn", "fakes.fake_supabase:app", "--host", "127.0.0.1",
         "--port", str(supabase_port), "--log-level", "warning"],
        cwd=str(_HERE), env=dict(os.environ), log_path=RESULTS_DIR / "fake_supabase.log")
    llm_proc, llm_log = _start_subprocess(
        [sys.executable, "-m", "uvicorn", "fakes.fake_llm:app", "--host", "127.0.0.1",
         "--port", str(llm_port), "--log-level", "warning"],
        cwd=str(_HERE), env=dict(os.environ), log_path=RESULTS_DIR / "fake_llm.log")

    all_results = []
    try:
        ok1 = await _wait_ok(f"{fake_supabase_url}/", timeout_s=20.0)
        ok2 = await _wait_ok(f"{fake_llm_url}/", timeout_s=20.0)
        if not (ok1 and ok2):
            raise RuntimeError("fakes never came up -- see fake_supabase.log / fake_llm.log")
        print(f"fakes up: supabase={fake_supabase_url} llm={fake_llm_url}", flush=True)

        for workers in worker_counts:
            port = args.server_port or _free_port()
            results = await _run_worker_count(
                workers, concurrency_stages, ramp_fn, args.hold_s, args.error_abort_pct,
                fake_supabase_url, fake_llm_url, args.failure_rate, port, os.getpid(),
            )
            all_results.extend(results)
    finally:
        _kill_tree(supabase_proc.pid)
        _kill_tree(llm_proc.pid)
        supabase_log.close()
        llm_log.close()

    with open(RESULTS_DIR / "summary.json", "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2)
    print("\n=== SUMMARY ===")
    for r in all_results:
        print(f"workers={r['workers']} concurrency={r['concurrency']:5d} "
              f"reqs={r['total_requests']:6d} err%={r['error_rate_pct']:5.1f} "
              f"ttfb_p95={r['ttfb_ms']['p95']} total_p95={r['total_ms']['p95']} "
              f"cpu%={r['cpu_percent_mean']} rss_max_mb={r['rss_during_mb_max']} "
              f"mb/stream={r['mb_per_open_stream']} gen_cpu%={r['generator_cpu_percent_mean']} "
              f"{'[GENERATOR BOTTLENECK]' if r['generator_likely_bottleneck'] else ''}")


if __name__ == "__main__":
    asyncio.run(main())
