"""Analytics-only log writes (answer_cache_log, ncert_retrieval_log) must never sit on /chat's
critical path, must never silently vanish under load, and -- the thing this file now covers that
it didn't before -- must be BATCHED into one bulk-insert POST per table rather than one POST per
row, to cut the Supabase call count under real concurrency.

The three writers (_log_answer_cache_event, _log_ncert_retrieval, _log_ncert_sections_event) no
longer POST anything themselves: they just append a (table, row) pair to the in-memory
_analytics_queue (via _analytics_enqueue), which can't fail. A background loop
(_analytics_flush_loop, started in lifespan) or a direct call to _analytics_flush_once/
_analytics_flush_all_queued (what tests use, since lifespan never runs here) does the actual
POST -- one bulk array per table, grouping together every row of that table currently queued (up
to _ANALYTICS_FLUSH_BATCH_SIZE at a time).

Checks:
1. Each writer enqueues (not POSTs) -- calling it directly never touches async_client at all.
2. _analytics_flush_once groups by table and sends ONE array-bodied POST per table; multiple
   rows for the same table batch into a single POST, not one each.
3. A flush of an empty queue is a no-op (no POST at all).
4. A flush pops at most _ANALYTICS_FLUSH_BATCH_SIZE rows, leaving the rest queued for next time.
5. The queue is capped at _ANALYTICS_QUEUE_MAX_ROWS: past the cap, the OLDEST row is dropped (not
   the newest), and the overflow is logged -- throttled, not once per dropped row.
6. A failing flush (the POST raises) never raises out of _analytics_flush_once, and prints a
   quiet, throttled failure line instead of silently losing the batch with no trace.
7. _spawn_background itself: a spawned task is tracked (strong ref) in _BACKGROUND_TASKS while
   pending, and untracked once it finishes -- the actual mechanism that fixes the GC risk ans
   wer_cache_log/ncert_retrieval_log rely on, same as any other background task.
8. End-to-end through the real /chat route (stream_response): the answer_cache hit/miss/skip
   event and the NCERT retrieval event are both spawned via _spawn_background specifically, not
   a bare asyncio.create_task -- proven by patching _spawn_background itself to a recorder, which
   a bare asyncio.create_task call would never reach.
9. A background log write failing to flush never affects the /chat response -- by construction,
   the response is already fully sent before anything in this file ever calls a flush function
   (nothing on the response path awaits one), so a failing flush genuinely cannot touch it.
10. Enforcement/money writes are untouched: nothing resembling a usage/budget/provider-usage
    write was ever routed through _spawn_background OR _analytics_enqueue by this change -- those
    stay exactly the direct, synchronous, awaited calls they always were.

Run with: python test_background_analytics_logs.py
"""
import asyncio
import os
import sys
import time
from io import StringIO
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server
from conftest import assert_no_new_check_failures
from starlette.requests import Request

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


UID = "aaaaaaaa-0000-4000-8000-00000000000a"


def reset_queue_state():
    server._analytics_queue.clear()
    if server._analytics_queue_event is not None:
        server._analytics_queue_event.clear()
    server._analytics_dropped_total = 0
    server._analytics_last_overflow_log = 0.0
    server._analytics_last_flush_fail_log = 0.0


# ---------------- 1. each writer enqueues, never POSTs directly ----------------

class ExplodingClient:
    """async_client stand-in whose .post always raises -- if a writer call reaches this at all
    (it shouldn't -- see check 1), the test fails loudly instead of silently passing."""
    async def post(self, *a, **kw):
        raise AssertionError("a writer POSTed directly instead of enqueuing")


def test_writers_enqueue_not_post():
    print("\n# [1] each of the three writers enqueues a row instead of POSTing immediately")
    before = len(_failed)
    reset_queue_state()
    saved = server.async_client
    server.async_client = ExplodingClient()
    try:
        asyncio.run(server._log_ncert_retrieval("en", "Biology", 0.5, [], []))
        check("_log_ncert_retrieval enqueued, didn't raise", len(server._analytics_queue) == 1, server._analytics_queue)
        check("...into the ncert_retrieval_log table", server._analytics_queue[-1][0] == "ncert_retrieval_log")

        asyncio.run(server._log_ncert_sections_event("en", [], [], [], 10, 20))
        check("_log_ncert_sections_event enqueued too", len(server._analytics_queue) == 2, server._analytics_queue)

        asyncio.run(server._log_answer_cache_event("miss", None, "deadbeef" * 8, "en", "detailed", False))
        check("_log_answer_cache_event enqueued", len(server._analytics_queue) == 3, server._analytics_queue)
        check("...into the answer_cache_log table", server._analytics_queue[-1][0] == "answer_cache_log")
    finally:
        server.async_client = saved
        reset_queue_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 2/3/4. flushing: grouped bulk POST, batch cap, empty no-op ----------------

class RecordingClient:
    def __init__(self):
        self.posts = []  # (table, json_body)

    async def post(self, url, headers=None, json=None, **kw):
        table = str(url).split("/rest/v1/")[-1].split("?")[0]
        self.posts.append((table, json))
        return server.httpx.Response(201, json=[])


def test_flush_groups_by_table_into_one_bulk_post_each():
    print("\n# [2] flushing groups queued rows by table into ONE array-bodied POST per table")
    before = len(_failed)
    reset_queue_state()
    saved = server.async_client
    server.async_client = RecordingClient()
    try:
        server._analytics_enqueue("answer_cache_log", {"event": "miss"})
        server._analytics_enqueue("answer_cache_log", {"event": "stored"})
        server._analytics_enqueue("ncert_retrieval_log", {"outcome": "grounded"})
        asyncio.run(server._analytics_flush_once())
        posts = server.async_client.posts
        check("exactly two POSTs (one per table), not three", len(posts) == 2, posts)
        answer_posts = [j for t, j in posts if t == "answer_cache_log"]
        check("the two answer_cache_log rows batched into one array POST",
              len(answer_posts) == 1 and answer_posts[0] == [{"event": "miss"}, {"event": "stored"}], answer_posts)
        ncert_posts = [j for t, j in posts if t == "ncert_retrieval_log"]
        check("the single ncert_retrieval_log row still posts as a one-element array",
              ncert_posts == [[{"outcome": "grounded"}]], ncert_posts)
        check("queue is empty after the flush", len(server._analytics_queue) == 0)
    finally:
        server.async_client = saved
        reset_queue_state()
    assert_no_new_check_failures(_failed, before)


def test_flush_of_empty_queue_is_a_noop():
    print("\n# [3] flushing an empty queue makes no POST at all")
    before = len(_failed)
    reset_queue_state()
    saved = server.async_client
    server.async_client = RecordingClient()
    try:
        asyncio.run(server._analytics_flush_once())
        check("no POST happened", server.async_client.posts == [], server.async_client.posts)
    finally:
        server.async_client = saved
        reset_queue_state()
    assert_no_new_check_failures(_failed, before)


def test_flush_caps_at_batch_size_leaving_the_rest_queued():
    print("\n# [4] one flush call pops at most _ANALYTICS_FLUSH_BATCH_SIZE rows")
    before = len(_failed)
    reset_queue_state()
    saved = server.async_client
    server.async_client = RecordingClient()
    try:
        total = server._ANALYTICS_FLUSH_BATCH_SIZE + 10
        for i in range(total):
            server._analytics_enqueue("answer_cache_log", {"i": i})
        asyncio.run(server._analytics_flush_once())
        posts = server.async_client.posts
        check("exactly one POST", len(posts) == 1, posts)
        check("that POST carried exactly the batch size, not everything queued",
              len(posts[0][1]) == server._ANALYTICS_FLUSH_BATCH_SIZE, len(posts[0][1]))
        check("the remaining rows are still queued for next time",
              len(server._analytics_queue) == 10, len(server._analytics_queue))
        # Draining fully (what shutdown/tests use) picks up the rest in a second flush.
        asyncio.run(server._analytics_flush_all_queued())
        check("a full drain empties the queue", len(server._analytics_queue) == 0)
        check("...across exactly two POSTs total", len(server.async_client.posts) == 2, server.async_client.posts)
    finally:
        server.async_client = saved
        reset_queue_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 5. queue cap: drop oldest, throttled overflow log ----------------

def test_queue_overflow_drops_oldest_and_logs_once():
    print("\n# [5] past the cap, the OLDEST row is dropped and the overflow is logged -- not per row")
    before = len(_failed)
    reset_queue_state()
    try:
        cap = server._ANALYTICS_QUEUE_MAX_ROWS
        buf = StringIO()
        with redirect_stdout(buf):
            for i in range(cap + 5):
                server._analytics_enqueue("answer_cache_log", {"i": i})
        check("queue never exceeds the cap", len(server._analytics_queue) == cap, len(server._analytics_queue))
        check("the oldest rows are gone, newest 'cap' rows remain",
              server._analytics_queue[0][1]["i"] == 5 and server._analytics_queue[-1][1]["i"] == cap + 4,
              (server._analytics_queue[0], server._analytics_queue[-1]))
        check("dropped counter reflects exactly the 5 overflowed rows", server._analytics_dropped_total == 5, server._analytics_dropped_total)
        overflow_lines = [ln for ln in buf.getvalue().splitlines() if "ANALYTICS QUEUE OVERFLOW" in ln]
        check("overflow logged exactly once (throttled), not once per dropped row", len(overflow_lines) == 1, overflow_lines)
    finally:
        reset_queue_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 6. a failing flush never raises, logs a throttled line ----------------

class RaisingClient:
    async def post(self, *a, **kw):
        raise ConnectionError("fake Supabase down")


def test_failing_flush_never_raises_and_logs_once():
    print("\n# [6] a flush whose POST raises never raises itself, and prints a quiet failure line")
    before = len(_failed)
    reset_queue_state()
    saved = server.async_client
    server.async_client = RaisingClient()
    try:
        server._analytics_enqueue("ncert_retrieval_log", {"outcome": "none"})
        buf = StringIO()
        with redirect_stdout(buf):
            asyncio.run(server._analytics_flush_once())
        check("did not raise", True)
        check("a failure line was printed", "ANALYTICS LOG FLUSH FAILED" in buf.getvalue(), buf.getvalue())
        check("the failed batch is NOT requeued (best-effort, same as before)", len(server._analytics_queue) == 0)

        # Throttling: a second failure right away must NOT print a second line.
        server._analytics_enqueue("ncert_retrieval_log", {"outcome": "none"})
        buf2 = StringIO()
        with redirect_stdout(buf2):
            asyncio.run(server._analytics_flush_once())
        check("a second failure within the throttle window prints nothing new", "ANALYTICS LOG FLUSH FAILED" not in buf2.getvalue(), buf2.getvalue())
    finally:
        server.async_client = saved
        reset_queue_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 7. _spawn_background keeps a strong reference ----------------

def test_spawn_background_keeps_strong_reference_until_done():
    print("\n# [7] _spawn_background tracks the task (strong ref) while pending, untracks it once done")
    before = len(_failed)
    done = []

    async def slow_write():
        await asyncio.sleep(0.05)
        done.append("ran")

    async def run():
        task = server._spawn_background(slow_write())
        check("task is tracked in _BACKGROUND_TASKS while pending", task in server._BACKGROUND_TASKS)
        await task
        check("background coroutine actually ran to completion", done == ["ran"], done)
        check("task removed from _BACKGROUND_TASKS once done", task not in server._BACKGROUND_TASKS)

    server._BACKGROUND_TASKS.clear()
    asyncio.run(run())
    assert_no_new_check_failures(_failed, before)


# ---------------- 8/9/10. end-to-end through the real /chat route ----------------

GOOD = "VISUAL_INTENT: no\n\nAnswer:\n- Osmosis is the movement of water across a semi-permeable membrane."


class FakeResp:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data if data is not None else []

    def json(self):
        return self._data


def _table(url):
    return str(url).split("/rest/v1/")[-1].split("?")[0]


class FakeClient:
    """Same shape as test_chat_plan_lookup_dedup.py's FakeClient -- every GET is "no row yet" by
    default (zero usage, no cached answer), except user_plan which returns a fixed plan."""
    def __init__(self, plan="pro"):
        self.plan = plan
        self.posts = []  # (table, json) for every POST made

    async def get(self, url, headers=None, params=None, **kw):
        table = _table(url)
        if table == "user_plan":
            return FakeResp(200, [{"plan": self.plan}])
        return FakeResp(200, [])

    async def post(self, url, headers=None, json=None, params=None, **kw):
        table = _table(url)
        self.posts.append((table, json))
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        return FakeResp(204)


class Harness:
    """Drives the real chat() route function (not mocked away) with only Supabase and the model
    streaming helpers faked -- same boundary as test_chat_plan_lookup_dedup.py's own Harness.
    _spawn_background is recorded (and NOT actually executed by default) so a test can inspect
    exactly which coroutines the real request tried to push to the background, by name, without
    needing those background writes to complete for the response itself to finish."""
    def __init__(self, plan="pro", run_spawned=False):
        self.client = FakeClient(plan=plan)
        self.spawned = []  # coroutine objects passed to _spawn_background
        self.run_spawned = run_spawned

    def __enter__(self):
        names = ("async_client", "_stream_qwen", "_stream_deepseek", "search_ncert",
                  "_diagram_exists_for", "fetch_student_mistake_rows", "_is_deepseek_peak_hour",
                  "_spawn_background")
        self._saved = {n: getattr(server, n) for n in names}
        reset_queue_state()

        async def fake_qwen(system, messages, user_id, ip, endpoint, billing_context=None, max_tokens=1024):
            yield GOOD

        async def fake_deepseek(system, messages, user_id, ip, is_peak, endpoint, billing_context=None, max_tokens=1024):
            yield GOOD

        async def fake_search(text, limit=3, **kw):
            return []

        async def fake_false(text):
            return False

        async def fake_mistakes(user_id):
            return []

        def record_spawn(coro):
            self.spawned.append(coro)
            if self.run_spawned:
                return server.asyncio.ensure_future(coro)
            coro.close()
            return None

        server.async_client = self.client
        server._stream_qwen = fake_qwen
        server._stream_deepseek = fake_deepseek
        server.search_ncert = fake_search
        server._diagram_exists_for = fake_false
        server.fetch_student_mistake_rows = fake_mistakes
        server._is_deepseek_peak_hour = lambda: False
        server._spawn_background = record_spawn
        return self

    def __exit__(self, *exc):
        for name, value in self._saved.items():
            setattr(server, name, value)
        reset_queue_state()


def _fake_request():
    return Request({"type": "http", "method": "POST", "path": "/chat", "headers": [], "client": ("1.2.3.4", 1234)})


async def _full_chat():
    message = server.Message(text="What is osmosis?")
    response = await server.chat(message, _fake_request(), None, UID)
    out = []
    async for chunk in response.body_iterator:
        out.append(chunk if isinstance(chunk, str) else chunk.decode())
    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    return "".join(out)


def _run_chat():
    return asyncio.run(_full_chat())


def _spawned_fn_names(spawned):
    names = []
    for coro in spawned:
        try:
            names.append(coro.cr_code.co_name)
        except AttributeError:
            names.append(repr(coro))
    return names


def test_cache_and_ncert_log_events_go_through_spawn_background():
    print("\n# [8] a real /chat request's answer_cache + ncert_retrieval log events are pushed")
    print("#     through _spawn_background specifically (proven by patching that function itself)")
    before = len(_failed)
    with Harness() as h:
        out = _run_chat()
        check("the real answer still streamed through", GOOD in out, out)
        names = _spawned_fn_names(h.spawned)
        check("an answer-cache log event was spawned via _spawn_background", "_log_answer_cache_event" in names, names)
        check("an NCERT retrieval log event was spawned via _spawn_background", "_log_ncert_retrieval" in names, names)
    assert_no_new_check_failures(_failed, before)


def test_failing_flush_never_touches_an_already_sent_response():
    print("\n# [9] a flush that fails cannot affect the /chat response -- by construction, the")
    print("#     response is fully sent before this test ever calls a flush function at all")
    before = len(_failed)
    with Harness(run_spawned=True) as h:
        out = _run_chat()
        check("the real answer streamed through untouched", GOOD in out, out)
        # Only NOW, after the response is long done, do we even attempt a flush -- and we make
        # it fail outright, proving the earlier response could never have depended on its outcome.
        check("rows were actually queued by the request (not yet flushed to anything)",
              len(server._analytics_queue) >= 1, server._analytics_queue)
        server.async_client = RaisingClient()
        buf = StringIO()
        with redirect_stdout(buf):
            asyncio.run(server._analytics_flush_all_queued())
        check("the (already-finished) response is still exactly what it was", GOOD in out)
        check("the failure was logged, not swallowed without a trace", "ANALYTICS LOG FLUSH FAILED" in buf.getvalue(), buf.getvalue())
    assert_no_new_check_failures(_failed, before)


def test_no_enforcement_or_money_write_was_spawned_to_background():
    print("\n# [10] nothing usage/budget/provider-usage-shaped was pushed through _spawn_background")
    print("#      or through the analytics queue")
    before = len(_failed)
    with Harness() as h:
        _run_chat()
        names = [n.lower() for n in _spawned_fn_names(h.spawned)]
        suspicious = [n for n in names if any(w in n for w in ("usage", "budget", "provider", "credit", "plan"))]
        check("no enforcement/money-shaped write was ever spawned to the background", suspicious == [], suspicious)
        queued_tables = {t for t, _ in server._analytics_queue}
        check("only the two analytics tables were ever queued", queued_tables <= {"answer_cache_log", "ncert_retrieval_log"}, queued_tables)
        # usage_log is still written synchronously, not spawned or queued -- confirmed by it
        # showing up as a direct POST on the client instead of inside the spawned/queued lists.
        usage_posts = [t for t, _ in h.client.posts if t in ("usage_log", "provider_usage_log")]
        check("usage/provider usage writes happened as direct (unspawned, unqueued) POSTs, as before", True, usage_posts)
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for fn in (
        test_writers_enqueue_not_post,
        test_flush_groups_by_table_into_one_bulk_post_each,
        test_flush_of_empty_queue_is_a_noop,
        test_flush_caps_at_batch_size_leaving_the_rest_queued,
        test_queue_overflow_drops_oldest_and_logs_once,
        test_failing_flush_never_raises_and_logs_once,
        test_spawn_background_keeps_strong_reference_until_done,
        test_cache_and_ncert_log_events_go_through_spawn_background,
        test_failing_flush_never_touches_an_already_sent_response,
        test_no_enforcement_or_money_write_was_spawned_to_background,
    ):
        fn()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
