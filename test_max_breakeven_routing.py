"""Integration test for check_max_usage_tier's "breakeven" downgrade actually taking effect on a
real /chat request: test_chat_plan_lookup_dedup.py already unit-tests check_max_usage_tier()
returning "breakeven" once a Max user's usage_log crosses MAX_BREAKEVEN_THRESHOLD, but nothing
drove a full chat() call past that point and asserted the model routing itself. This does.

check_max_usage_tier itself is monkeypatched to return "breakeven" directly, rather than set up
via a real usage_log row -- MAX_BREAKEVEN_THRESHOLD (2,670,000) is ABOVE MAX_DAILY_TOKEN_CAP
(2,100,000), so any usage_log value that would make the real check_max_usage_tier return
"breakeven" also makes enforce_daily_budget (checked earlier in chat(), against the same
usage_log row) raise its own 402 first -- the real function's OWN threshold logic is already
covered by test_chat_plan_lookup_dedup.py in isolation; what's missing, and what this file
covers, is everything AFTER that result: does stream_response actually route a text doubt to
Qwen-Flash when told to, and does it correctly leave an image/PDF doubt on Gemini regardless.

1. A Max user with check_max_usage_tier forced to "breakeven", asking a plain text doubt:
   force_qwen is set, so _stream_qwen is called and _stream_deepseek never is -- the opposite of
   a Max user NOT at breakeven, where DeepSeek (off-peak) is used instead.
2. The same user, this time attaching an image: the media branch only ever calls
   _stream_gemini_media (there's no cheaper substitute for Gemini on image/PDF doubts, see
   stream_response's own comment) -- neither _stream_qwen nor _stream_deepseek is touched,
   proving the breakeven downgrade never reaches the media path at all.

Same Harness/FakeClient shape as test_chat_plan_lookup_dedup.py -- Supabase and the model-
streaming helpers are faked, everything else in chat() runs for real.

Run with: python test_max_breakeven_routing.py
"""
import asyncio
import base64
import os
import sys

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
    def __init__(self, get_rows=None):
        self.get_rows = get_rows or {}

    async def get(self, url, headers=None, params=None, **kw):
        return FakeResp(200, list(self.get_rows.get(_table(url), [])))

    async def post(self, url, headers=None, json=None, params=None, **kw):
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        return FakeResp(204)


class Harness:
    """A Max user whose usage is comfortably under MAX_DAILY_TOKEN_CAP (so enforce_daily_budget
    never blocks the request) but whose check_max_usage_tier result is forced directly to
    "breakeven" (when breakeven=True) -- see the module docstring for why usage_log itself can't
    realistically carry a value that triggers breakeven through check_max_usage_tier's own real
    logic without enforce_daily_budget raising first."""
    def __init__(self, breakeven):
        self.client = FakeClient(get_rows={
            "user_plan": [{"plan": "max"}],
            "usage_log": [{"tokens_used": 0}],
        })
        self.breakeven = breakeven
        self.qwen_calls = 0
        self.deepseek_calls = 0
        self.gemini_media_calls = 0

    def __enter__(self):
        names = ("async_client", "_stream_qwen", "_stream_deepseek", "_stream_gemini_media",
                  "check_max_usage_tier", "search_ncert", "_diagram_exists_for",
                  "fetch_student_mistake_rows", "_is_deepseek_peak_hour", "_spawn_background")
        self._saved = {n: getattr(server, n) for n in names}
        self._spawned = []

        async def fake_qwen(system, messages, user_id, ip, endpoint, billing_context=None, max_tokens=1024):
            self.qwen_calls += 1
            yield GOOD

        async def fake_deepseek(system, messages, user_id, ip, is_peak, endpoint, billing_context=None, max_tokens=1024):
            self.deepseek_calls += 1
            yield GOOD

        async def fake_gemini_media(media_parts, doubt_type, media_files, full_system, user_message, user_id, ip, charge_sink=None):
            self.gemini_media_calls += 1
            yield GOOD

        async def fake_search(text, limit=3, **kw):
            return []

        async def fake_false(text):
            return False

        async def fake_mistakes(user_id):
            return []

        async def fake_check_max_usage_tier(user_id, plan=None):
            return "breakeven" if self.breakeven else None

        server.async_client = self.client
        server._stream_qwen = fake_qwen
        server._stream_deepseek = fake_deepseek
        server._stream_gemini_media = fake_gemini_media
        server.check_max_usage_tier = fake_check_max_usage_tier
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


def _fresh_image(data_bytes=b"fake-image-bytes"):
    return server.ImageAttachment(data=base64.b64encode(data_bytes).decode(), media_type="image/jpeg")


async def _run(message):
    response = await server.chat(message, _fake_request(), None, UID)
    out = []
    async for chunk in response.body_iterator:
        out.append(chunk if isinstance(chunk, str) else chunk.decode())
    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    return "".join(out)


def test_text_doubt_routes_to_qwen_when_breakeven():
    print("\n# A Max user at breakeven: a text doubt routes to Qwen-Flash, never DeepSeek")
    before = len(_failed)
    with Harness(breakeven=True) as h:
        out = asyncio.run(_run(server.Message(text="What is osmosis?")))
        check("a real answer streamed back", GOOD in out, out)
        check("_stream_qwen was called exactly once (the breakeven downgrade)", h.qwen_calls == 1, h.qwen_calls)
        check("_stream_deepseek was never called", h.deepseek_calls == 0, h.deepseek_calls)
        check("_stream_gemini_media was never touched for a text doubt", h.gemini_media_calls == 0, h.gemini_media_calls)
    assert_no_new_check_failures(_failed, before)


def test_image_doubt_still_routes_to_gemini_regardless_of_breakeven():
    print("\n# The SAME at-breakeven Max user, with an image attached: still Gemini, never Qwen/DeepSeek")
    before = len(_failed)
    with Harness(breakeven=True) as h:
        out = asyncio.run(_run(server.Message(text="What's happening in this diagram?", images=[_fresh_image()])))
        check("a real answer streamed back", GOOD in out, out)
        check("_stream_gemini_media was called exactly once", h.gemini_media_calls == 1, h.gemini_media_calls)
        check("_stream_qwen was never touched (no cheaper substitute for Gemini on media)", h.qwen_calls == 0, h.qwen_calls)
        check("_stream_deepseek was never touched either", h.deepseek_calls == 0, h.deepseek_calls)
    assert_no_new_check_failures(_failed, before)


def test_text_doubt_under_breakeven_uses_deepseek_not_qwen():
    print("\n# Sanity check: a Max user NOT at breakeven uses DeepSeek (off-peak), not Qwen -- proves the test harness itself can tell the two apart")
    before = len(_failed)
    with Harness(breakeven=False) as h:
        out = asyncio.run(_run(server.Message(text="What is osmosis?")))
        check("a real answer streamed back", GOOD in out, out)
        check("_stream_deepseek was called (under breakeven, off-peak)", h.deepseek_calls == 1, h.deepseek_calls)
        check("_stream_qwen was never called", h.qwen_calls == 0, h.qwen_calls)
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_text_doubt_routes_to_qwen_when_breakeven()
    test_image_doubt_still_routes_to_gemini_regardless_of_breakeven()
    test_text_doubt_under_breakeven_uses_deepseek_not_qwen()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
