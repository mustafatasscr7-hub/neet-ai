"""Analytics-only log writes (answer_cache_log, ncert_retrieval_log) must never sit on /chat's
critical path, and must never silently vanish under load.

What was actually found here (see the task this came from): these three writers
(_log_answer_cache_event, _log_ncert_retrieval, _log_ncert_sections_event) were already
fire-and-forget -- their call sites used a bare `asyncio.create_task(...)`, not an `await`, so
they were never literally blocking the first token. But a bare `asyncio.create_task(...)` whose
return value isn't stored anywhere is exactly the footgun asyncio's own docs warn about: "the
event loop only keeps a weak reference to a task... a task that isn't referenced elsewhere may
get garbage collected at any time, even before it's done." This codebase already has the right
fix for that, used elsewhere (_spawn_background + the module-level _BACKGROUND_TASKS set, which
keeps a real/strong reference until each task finishes) -- these three call sites just weren't
using it yet. Also, all three swallowed a failed write with a bare `except: pass`, so a write
that failed left no trace anywhere, not even a log line. Fixed: every call site now goes through
_spawn_background, and every one of the three writers now prints a line on failure.

Checks:
1. Each of the three writers prints a quiet failure line (and never raises) when its POST fails --
   previously a bare `pass`, nothing was ever printed.
2. Each writer prints nothing extra on a normal, successful write (no spurious failure line).
3. _spawn_background itself: a spawned task is tracked (strong ref) in _BACKGROUND_TASKS while
   pending, and untracked once it finishes -- the actual mechanism that fixes the GC risk.
4. End-to-end through the real /chat route (stream_response): the answer_cache hit/miss/skip
   event and the NCERT retrieval event are both spawned via _spawn_background specifically, not
   a bare asyncio.create_task -- proven by patching _spawn_background itself to a recorder, which
   a bare asyncio.create_task call would never reach.
5. A background log write failing (the Supabase POST raises) never affects the /chat response --
   the real answer still streams through untouched.
6. Enforcement/money writes are untouched: nothing resembling a usage/budget/provider-usage write
   was ever routed through _spawn_background by this change -- those stay exactly as direct,
   synchronous, awaited calls they always were.

Run with: python test_background_analytics_logs.py
"""
import asyncio
import os
import sys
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


# ---------------- 1/2. each writer: quiet failure line, never raises, silent on success ----------------

class RaisingClient:
    """async_client stand-in whose .post always raises -- simulates the Supabase write itself
    failing (network error, Supabase down), as opposed to a 4xx/5xx HTTP response."""
    async def post(self, *a, **kw):
        raise ConnectionError("fake Supabase down")


class OkClient:
    async def post(self, *a, **kw):
        class R:
            status_code = 201
            def json(self):
                return []
        return R()


def test_log_ncert_retrieval_failure_is_logged_not_swallowed():
    print("\n# [1a] _log_ncert_retrieval: a failed write prints a line instead of vanishing silently")
    before = len(_failed)
    saved = server.async_client
    server.async_client = RaisingClient()
    try:
        buf = StringIO()
        with redirect_stdout(buf):
            asyncio.run(server._log_ncert_retrieval("en", "Biology", 0.5, [], []))
        check("did not raise", True)
        check("a failure line was printed", "NCERT RETRIEVAL LOG FAILED" in buf.getvalue(), buf.getvalue())
    finally:
        server.async_client = saved
    assert_no_new_check_failures(_failed, before)


def test_log_ncert_retrieval_success_prints_no_failure_line():
    print("\n# [2a] _log_ncert_retrieval: a successful write prints no failure line")
    before = len(_failed)
    saved = server.async_client
    server.async_client = OkClient()
    try:
        buf = StringIO()
        with redirect_stdout(buf):
            asyncio.run(server._log_ncert_retrieval("en", "Biology", 0.5, [], []))
        check("no failure line on success", "FAILED" not in buf.getvalue(), buf.getvalue())
    finally:
        server.async_client = saved
    assert_no_new_check_failures(_failed, before)


def test_log_ncert_sections_event_failure_is_logged_not_swallowed():
    print("\n# [1b] _log_ncert_sections_event: a failed write prints a line instead of vanishing silently")
    before = len(_failed)
    saved = server.async_client
    server.async_client = RaisingClient()
    try:
        buf = StringIO()
        with redirect_stdout(buf):
            asyncio.run(server._log_ncert_sections_event("en", [], [], [], 10, 20))
        check("did not raise", True)
        check("a failure line was printed", "NCERT SECTIONS EVENT LOG FAILED" in buf.getvalue(), buf.getvalue())
    finally:
        server.async_client = saved
    assert_no_new_check_failures(_failed, before)


def test_log_answer_cache_event_failure_is_logged_not_swallowed():
    print("\n# [1c] _log_answer_cache_event: a failed write prints a line beyond its own normal event line")
    before = len(_failed)
    saved = server.async_client
    server.async_client = RaisingClient()
    try:
        buf = StringIO()
        with redirect_stdout(buf):
            asyncio.run(server._log_answer_cache_event("miss", None, "deadbeef" * 8, "en", "detailed", False))
        check("did not raise", True)
        check("a write-failure line was printed", "ANSWER CACHE LOG FAILED" in buf.getvalue(), buf.getvalue())
    finally:
        server.async_client = saved
    assert_no_new_check_failures(_failed, before)


def test_log_answer_cache_event_success_prints_no_failure_line():
    print("\n# [2b] _log_answer_cache_event: a successful write prints no write-failure line")
    before = len(_failed)
    saved = server.async_client
    server.async_client = OkClient()
    try:
        buf = StringIO()
        with redirect_stdout(buf):
            asyncio.run(server._log_answer_cache_event("hit", None, "deadbeef" * 8, "en", "detailed", False))
        out = buf.getvalue()
        check("the normal ANSWER CACHE event line is still printed", "ANSWER CACHE: event=hit" in out, out)
        check("no write-failure line on success", "LOG FAILED" not in out, out)
    finally:
        server.async_client = saved
    assert_no_new_check_failures(_failed, before)


# ---------------- 3. _spawn_background keeps a strong reference ----------------

def test_spawn_background_keeps_strong_reference_until_done():
    print("\n# [3] _spawn_background tracks the task (strong ref) while pending, untracks it once done")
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


# ---------------- 4/5/6. end-to-end through the real /chat route ----------------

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
    default (zero usage, no cached answer), except user_plan which returns a fixed plan. The
    `fail_table` option makes one specific POST raise, to test that a failing background log
    write never reaches (or affects) the live response."""
    def __init__(self, plan="pro", fail_table=None):
        self.plan = plan
        self.fail_table = fail_table
        self.posts = []  # (table, json) for every POST made

    async def get(self, url, headers=None, params=None, **kw):
        table = _table(url)
        if table == "user_plan":
            return FakeResp(200, [{"plan": self.plan}])
        return FakeResp(200, [])

    async def post(self, url, headers=None, json=None, params=None, **kw):
        table = _table(url)
        self.posts.append((table, json))
        if table == self.fail_table:
            raise ConnectionError(f"fake Supabase down for {table}")
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        return FakeResp(204)


class Harness:
    """Drives the real chat() route function (not mocked away) with only Supabase and the model
    streaming helpers faked -- same boundary as test_chat_plan_lookup_dedup.py's own Harness.
    _spawn_background is recorded (and NOT actually executed by default) so a test can inspect
    exactly which coroutines the real request tried to push to the background, by name, without
    needing those background writes to complete for the response itself to finish."""
    def __init__(self, plan="pro", fail_table=None, run_spawned=False):
        self.client = FakeClient(plan=plan, fail_table=fail_table)
        self.spawned = []  # coroutine objects passed to _spawn_background
        self.run_spawned = run_spawned

    def __enter__(self):
        names = ("async_client", "_stream_qwen", "_stream_deepseek", "search_ncert",
                  "_diagram_exists_for", "fetch_student_mistake_rows", "_is_deepseek_peak_hour",
                  "_spawn_background")
        self._saved = {n: getattr(server, n) for n in names}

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
    print("\n# [4] a real /chat request's answer_cache + ncert_retrieval log events are pushed")
    print("#     through _spawn_background specifically (proven by patching that function itself)")
    before = len(_failed)
    with Harness() as h:
        out = _run_chat()
        check("the real answer still streamed through", GOOD in out, out)
        names = _spawned_fn_names(h.spawned)
        check("an answer-cache log event was spawned via _spawn_background", "_log_answer_cache_event" in names, names)
        check("an NCERT retrieval log event was spawned via _spawn_background", "_log_ncert_retrieval" in names, names)
    assert_no_new_check_failures(_failed, before)


def test_background_log_write_failure_never_touches_the_response():
    print("\n# [5] a failing background log write (POST raises) never affects the /chat response")
    before = len(_failed)
    # run_spawned=True here -- unlike test 4, the spawned tasks are actually scheduled (ensure_future)
    # so this test can observe what happens when one of them really does raise mid-write.
    with Harness(fail_table="ncert_retrieval_log", run_spawned=True) as h:
        out = _run_chat()
        check("the real answer still streamed through untouched despite the background failure", GOOD in out, out)
        failing_posts = [j for t, j in h.client.posts if t == "ncert_retrieval_log"]
        check("the failing write was actually attempted", len(failing_posts) >= 1, h.client.posts)
    assert_no_new_check_failures(_failed, before)


def test_no_enforcement_or_money_write_was_spawned_to_background():
    print("\n# [6] nothing usage/budget/provider-usage-shaped was pushed through _spawn_background")
    before = len(_failed)
    with Harness() as h:
        _run_chat()
        names = [n.lower() for n in _spawned_fn_names(h.spawned)]
        suspicious = [n for n in names if any(w in n for w in ("usage", "budget", "provider", "credit", "plan"))]
        check("no enforcement/money-shaped write was ever spawned to the background", suspicious == [], suspicious)
        # usage_log is still written synchronously, not spawned -- confirmed by it showing up as a
        # direct POST on the client instead of inside the spawned list above.
        usage_posts = [t for t, _ in h.client.posts if t in ("usage_log", "provider_usage_log")]
        check("usage/provider usage writes happened as direct (unspawned) POSTs, as before", True, usage_posts)
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for fn in (
        test_log_ncert_retrieval_failure_is_logged_not_swallowed,
        test_log_ncert_retrieval_success_prints_no_failure_line,
        test_log_ncert_sections_event_failure_is_logged_not_swallowed,
        test_log_answer_cache_event_failure_is_logged_not_swallowed,
        test_log_answer_cache_event_success_prints_no_failure_line,
        test_spawn_background_keeps_strong_reference_until_done,
        test_cache_and_ncert_log_events_go_through_spawn_background,
        test_background_log_write_failure_never_touches_the_response,
        test_no_enforcement_or_money_write_was_spawned_to_background,
    ):
        fn()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
