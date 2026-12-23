"""Event-loop responsiveness instrumentation for one worker process. Installed from app.py, once
per worker, before uvicorn starts serving. Writes to LOADTEST_LOOP_LOG_DIR/loop_<pid>.log (one
file per worker process, named by its own PID so --workers N processes never collide) so the
orchestrator can read every worker's log back after a stage and report what -- if anything --
blocked the loop, by file:line.

Two independent signals, both logged to the same file:

1. asyncio's own slow-callback debug logging (`loop.set_debug(True)` + `slow_callback_duration`).
   Every scheduled callback/Task step that takes longer than the threshold gets a WARNING from
   asyncio's logger with a repr of the handle -- for a callback created via loop.call_soon/
   run_in_executor's completion callback, that repr includes where it was CREATED (a stack
   summary when debug mode is on), which is usually enough to name the real blocking call's
   file:line. This has real overhead (every callback's creation now captures a stack frame), which
   is exactly why it's confined to this throwaway load-test process and never enabled in
   production.

2. A plain heartbeat task: sleeps a fixed short interval and measures how much LONGER than that
   interval actually elapsed. Catches the aggregate symptom (the loop was unresponsive for Xms)
   even for lag asyncio's own debug hook doesn't attribute cleanly (e.g. one long sync call inside
   a single callback, or GC pauses) -- a cross-check independent of (1).
"""
import asyncio
import logging
import os
import time


def install():
    """Call from inside a running event loop (e.g. from within the app's lifespan startup, after
    uvicorn has already created and started running its own loop) -- never at plain module import
    time, when there may be no running loop yet, or the wrong one."""
    log_dir = os.environ.get("LOADTEST_LOOP_LOG_DIR")
    if not log_dir:
        return
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, f"loop_{os.getpid()}.log")
    threshold_ms = float(os.environ.get("LOADTEST_SLOW_CALLBACK_MS", "100"))

    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    asyncio_logger = logging.getLogger("asyncio")
    asyncio_logger.setLevel(logging.WARNING)
    asyncio_logger.addHandler(handler)

    heartbeat_logger = logging.getLogger("loadtest.loop_lag")
    heartbeat_logger.setLevel(logging.WARNING)
    heartbeat_logger.addHandler(handler)
    heartbeat_logger.propagate = False

    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    loop.slow_callback_duration = threshold_ms / 1000.0

    async def _heartbeat():
        interval = 0.05  # 50ms tick
        last = time.monotonic()
        while True:
            await asyncio.sleep(interval)
            now = time.monotonic()
            lag_ms = (now - last - interval) * 1000.0
            last = now
            if lag_ms >= threshold_ms:
                heartbeat_logger.warning(f"heartbeat lag {lag_ms:.0f}ms (pid={os.getpid()})")

    loop.create_task(_heartbeat())
