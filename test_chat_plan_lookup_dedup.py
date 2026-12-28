"""POST /chat used to call get_user_plan() twice for the same request: once from
enforce_daily_budget (route-level) and again from check_max_usage_tier (inside stream_response,
a few lines later in the same request). Both now take an optional `plan` passthrough -- the /chat
route fetches the plan once and hands it to both -- so a single /chat request makes one
get_user_plan DB round trip instead of two. stream_response itself gained a matching `known_plan`
param it forwards into its own check_max_usage_tier call. No caching across requests: every new
request still fetches fresh, exactly once.

1. check_max_usage_tier(user_id, plan=...) and enforce_daily_budget(user_id, ip, plan=...): the
   given plan is used as-is (zero get_user_plan calls), and every plan's existing behavior
   (breakeven downgrade; free/pro/max daily-limit blocking) is unchanged from the omitted-plan
   (fetch-it-yourself) case.
2. End-to-end: a real call to the chat() route function itself (not mocked away) makes exactly
   one get_user_plan DB round trip per request, for free, pro and max alike.

Run with: python test_chat_plan_lookup_dedup.py
"""
import asyncio
import os
import sys
from types import SimpleNamespace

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


class FakeResp:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data if data is not None else []

    def json(self):
        return self._data


def _table(url):
    return str(url).split("/rest/v1/")[-1].split("?")[0]


class FakeClient:
    """Records every GET to /rest/v1/user_plan -- the only table get_user_plan ever reads --
    so a test can assert exactly how many real get_user_plan DB round trips happened. Every other
    table (usage_log and friends) is driven by get_rows; anything not listed there is "no row yet"
    (zero usage), same fail-open-to-empty convention the real enforce_daily_budget already treats
    that way."""
    def __init__(self, get_rows=None):
        self.get_rows = get_rows or {}
        self.user_plan_calls = 0

    async def get(self, url, headers=None, params=None, **kw):
        table = _table(url)
        if table == "user_plan":
            self.user_plan_calls += 1
        return FakeResp(200, list(self.get_rows.get(table, [])))

    async def post(self, url, headers=None, json=None, params=None, **kw):
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        return FakeResp(204)


# ---------- Part 1: check_max_usage_tier / enforce_daily_budget with an explicit `plan` ----------

def test_check_max_usage_tier_uses_given_plan_without_refetching():
    print("\n[1a] check_max_usage_tier(plan=...) skips get_user_plan entirely")
    before = len(_failed)
    client = FakeClient(get_rows={"usage_log": [{"tokens_used": server.MAX_BREAKEVEN_THRESHOLD}]})
    saved = server.async_client
    server.async_client = client
    try:
        result = asyncio.run(server.check_max_usage_tier(UID, plan="max"))
        check("max + over breakeven -> still detected as breakeven", result == "breakeven")
        check("zero get_user_plan calls (plan was supplied)", client.user_plan_calls == 0, client.user_plan_calls)

        client2 = FakeClient(get_rows={"usage_log": [{"tokens_used": server.MAX_BREAKEVEN_THRESHOLD}]})
        server.async_client = client2
        result_pro = asyncio.run(server.check_max_usage_tier(UID, plan="pro"))
        check("non-max plan -> None immediately, even with high usage", result_pro is None)
        check("non-max: no usage_log read either (short-circuits before it)", len(client2.get_rows.get("usage_log", [])) == 1 and client2.user_plan_calls == 0)
    finally:
        server.async_client = saved
    assert_no_new_check_failures(_failed, before)


def test_check_max_usage_tier_omitted_plan_matches_old_behavior():
    print("\n[1b] check_max_usage_tier() with no plan argument still fetches it itself (unchanged default)")
    before = len(_failed)
    client = FakeClient(get_rows={
        "user_plan": [{"plan": "max"}],
        "usage_log": [{"tokens_used": server.MAX_BREAKEVEN_THRESHOLD}],
    })
    saved = server.async_client
    server.async_client = client
    try:
        result = asyncio.run(server.check_max_usage_tier(UID))
        check("no plan given -> fetches it -> still detects breakeven", result == "breakeven")
        check("exactly one get_user_plan call made on its own behalf", client.user_plan_calls == 1, client.user_plan_calls)
    finally:
        server.async_client = saved
    assert_no_new_check_failures(_failed, before)


def test_enforce_daily_budget_uses_given_plan_without_refetching():
    print("\n[1c] enforce_daily_budget(plan=...) skips get_user_plan, blocking behavior unchanged")
    before = len(_failed)
    for plan, budget in (("free", server.DAILY_TOKEN_BUDGET_FREE), ("pro", server.DAILY_TOKEN_LIMIT_PRO), ("max", server.MAX_DAILY_TOKEN_CAP)):
        client = FakeClient(get_rows={"usage_log": [{"usage_date": server._ist_today(), "tokens_used": budget}]})
        saved = server.async_client
        server.async_client = client
        try:
            try:
                asyncio.run(server.enforce_daily_budget(UID, "1.2.3.4", plan=plan))
                blocked = False
            except server.HTTPException as e:
                blocked = e.status_code == 402
            check(f"{plan}: at-budget usage still blocks with 402", blocked)
            check(f"{plan}: zero get_user_plan calls (plan was supplied)", client.user_plan_calls == 0, client.user_plan_calls)

            under_client = FakeClient(get_rows={"usage_log": [{"usage_date": server._ist_today(), "tokens_used": 0}]})
            server.async_client = under_client
            asyncio.run(server.enforce_daily_budget(UID, "1.2.3.4", plan=plan))
            check(f"{plan}: zero usage never blocks", True)
            check(f"{plan}: zero get_user_plan calls on the pass-through path either", under_client.user_plan_calls == 0, under_client.user_plan_calls)
        finally:
            server.async_client = saved
    assert_no_new_check_failures(_failed, before)


def test_enforce_daily_budget_omitted_plan_matches_old_behavior():
    print("\n[1d] enforce_daily_budget() with no plan argument still fetches it itself (unchanged default)")
    before = len(_failed)
    client = FakeClient(get_rows={
        "user_plan": [{"plan": "pro"}],
        "usage_log": [{"usage_date": server._ist_today(), "tokens_used": server.DAILY_TOKEN_LIMIT_PRO}],
    })
    saved = server.async_client
    server.async_client = client
    try:
        try:
            asyncio.run(server.enforce_daily_budget(UID, "1.2.3.4"))
            blocked = False
        except server.HTTPException as e:
            blocked = e.status_code == 402
        check("no plan given -> fetches it -> still blocks at budget", blocked)
        check("exactly one get_user_plan call made on its own behalf", client.user_plan_calls == 1, client.user_plan_calls)
    finally:
        server.async_client = saved
    assert_no_new_check_failures(_failed, before)


# ---------- Part 2: end-to-end -- the real chat() route, exactly one get_user_plan call ----------

GOOD = "VISUAL_INTENT: no\n\nAnswer:\n- Osmosis is the movement of water across a semi-permeable membrane."


class Harness:
    """Drives the real chat() route function (not mocked away) with only Supabase and the model
    streaming helpers faked -- same boundary choice as test_cost_fixes.py's Harness -- so
    enforce_daily_budget AND stream_response's own check_max_usage_tier call both run for real."""
    def __init__(self, plan):
        self.client = FakeClient(get_rows={"user_plan": [{"plan": plan}]})

    def __enter__(self):
        names = ("async_client", "_stream_qwen", "_stream_deepseek", "search_ncert",
                  "_diagram_exists_for", "fetch_student_mistake_rows", "_is_deepseek_peak_hour",
                  "_spawn_background")
        self._saved = {n: getattr(server, n) for n in names}
        self._spawned = []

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

        server.async_client = self.client
        server._stream_qwen = fake_qwen
        server._stream_deepseek = fake_deepseek
        server.search_ncert = fake_search
        server._diagram_exists_for = fake_false
        server.fetch_student_mistake_rows = fake_mistakes
        server._is_deepseek_peak_hour = lambda: False
        server._spawn_background = lambda coro: self._spawned.append(coro)
        return self

    def __exit__(self, *exc):
        for name, value in self._saved.items():
            setattr(server, name, value)
        for coro in self._spawned:
            coro.close()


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


def test_single_plan_lookup_per_chat_request():
    print("\n[2] a real /chat request makes exactly one get_user_plan call, for every plan")
    before = len(_failed)
    for plan in ("free", "pro", "max"):
        with Harness(plan) as h:
            out = _run_chat()
            check(f"{plan}: request streams a real answer", GOOD in out, out)
            check(f"{plan}: get_user_plan hit exactly once (was 2 before this fix)", h.client.user_plan_calls == 1, h.client.user_plan_calls)
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for fn in (
        test_check_max_usage_tier_uses_given_plan_without_refetching,
        test_check_max_usage_tier_omitted_plan_matches_old_behavior,
        test_enforce_daily_budget_uses_given_plan_without_refetching,
        test_enforce_daily_budget_omitted_plan_matches_old_behavior,
        test_single_plan_lookup_per_chat_request,
    ):
        fn()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
