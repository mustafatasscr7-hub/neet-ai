"""Regression test for server.py's POST /client-errors (mobile app's native markdown renderer
error reporting, see client_errors.sql).

Run with: python test_client_errors.py
Plain pass/fail harness like test_cost_fixes.py. Fully offline: async_client is a recording fake
and TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID are set to dummy values so the alert path runs without
hitting the real Supabase or Telegram APIs.

Covers:
1. A full valid payload inserts into client_errors and sends exactly one Telegram alert.
2. A second report with the same (context, message) signature within
   CLIENT_ERROR_ALERT_DEDUP_SECONDS still inserts into client_errors but does NOT re-alert.
3. A different signature alerts again even inside that window.
4. Malformed payloads (missing fields, wrong types, non-dict body, invalid/empty JSON) never
   500 -- the endpoint always returns {"ok": True} and still inserts a best-effort row.
5. Missing Telegram env vars: the insert still happens, no Telegram call is attempted.
"""
import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server
from starlette.requests import Request

import pytest
from conftest import assert_no_new_check_failures

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    """Same pytest-visibility gap as test_answer_quality_fixes.py/test_no_service_key_bearer.py --
    without this, pytest reports every test_* function here as PASSED regardless of what
    check() recorded, since none of them use a bare assert."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


class FakeResp:
    def __init__(self, status_code=201):
        self.status_code = status_code

    def json(self):
        return []


class FakeClient:
    """Records every POST, split into the Supabase insert vs. the Telegram sendMessage call by
    URL shape (no /rest/v1/ table name for Telegram)."""
    def __init__(self):
        self.supabase_posts = []
        self.telegram_posts = []

    async def post(self, url, headers=None, json=None, params=None, **kw):
        if "api.telegram.org" in str(url):
            self.telegram_posts.append(SimpleNamespace(url=url, json=json or {}))
        else:
            self.supabase_posts.append(SimpleNamespace(url=url, headers=headers or {}, json=json or {}))
        return FakeResp(201)


def make_request(body_bytes):
    sent = {"done": False}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": body_bytes, "more_body": False}

    return Request(
        {"type": "http", "method": "POST", "path": "/client-errors",
         "headers": [(b"content-type", b"application/json")], "client": ("1.2.3.4", 1234)},
        receive,
    )


def setup():
    server.TELEGRAM_BOT_TOKEN = "test-token"
    server.TELEGRAM_CHAT_ID = "test-chat"
    server._client_error_alert_last_sent.clear()
    fake = FakeClient()
    server.async_client = fake
    return fake


def test_full_payload_inserts_and_alerts():
    print("\n[1] full valid payload")
    fake = setup()
    req = make_request(
        b'{"platform": "ios", "context": "markdown-render", "message": "bad token", '
        b'"snippet": "**unterminated", "user_id": "u-1"}'
    )
    out = asyncio.run(server.report_client_error(req))
    check("returns ok:true", out == {"ok": True})
    check("exactly one row inserted", len(fake.supabase_posts) == 1)
    row = fake.supabase_posts[0].json if fake.supabase_posts else {}
    check("platform stored", row.get("platform") == "ios")
    check("context stored", row.get("context") == "markdown-render")
    check("message stored", row.get("message") == "bad token")
    check("snippet stored", row.get("snippet") == "**unterminated")
    check("user_id stored", row.get("user_id") == "u-1")
    check("exactly one telegram alert sent", len(fake.telegram_posts) == 1)
    text = fake.telegram_posts[0].json.get("text", "") if fake.telegram_posts else ""
    check("alert mentions platform/context/message",
          "ios" in text and "markdown-render" in text and "bad token" in text, text)


def test_dedup_within_window():
    print("\n[2] same (context, message) signature twice -- only one alert")
    fake = setup()
    req1 = make_request(b'{"platform": "android", "context": "md", "message": "boom", "snippet": "x"}')
    req2 = make_request(b'{"platform": "android", "context": "md", "message": "boom", "snippet": "y"}')
    asyncio.run(server.report_client_error(req1))
    asyncio.run(server.report_client_error(req2))
    check("both occurrences inserted", len(fake.supabase_posts) == 2)
    check("only one telegram alert sent (deduped)", len(fake.telegram_posts) == 1)


def test_different_signature_alerts_again():
    print("\n[3] different signature alerts independently")
    fake = setup()
    req1 = make_request(b'{"context": "a", "message": "boom"}')
    req2 = make_request(b'{"context": "b", "message": "boom"}')
    asyncio.run(server.report_client_error(req1))
    asyncio.run(server.report_client_error(req2))
    check("two distinct alerts sent", len(fake.telegram_posts) == 2)


def test_malformed_payloads_never_500():
    print("\n[4] malformed payloads never crash the handler")
    fake = setup()
    cases = [
        b'not json at all',
        b'{}',
        b'[]',
        b'{"platform": 123, "context": null, "message": ["x"], "snippet": true}',
        b'',
    ]
    for body in cases:
        req = make_request(body)
        try:
            out = asyncio.run(server.report_client_error(req))
            check(f"no crash on {body!r}", out == {"ok": True})
        except Exception as e:
            check(f"no crash on {body!r}", False, f"raised {type(e).__name__}: {e}")
    check("every case still produced an insert", len(fake.supabase_posts) == len(cases))


def test_no_telegram_creds_is_a_silent_noop():
    print("\n[5] missing Telegram env vars: insert still happens, no crash")
    fake = setup()
    server.TELEGRAM_BOT_TOKEN = None
    server.TELEGRAM_CHAT_ID = None
    req = make_request(b'{"context": "c", "message": "m"}')
    out = asyncio.run(server.report_client_error(req))
    check("returns ok:true", out == {"ok": True})
    check("row still inserted", len(fake.supabase_posts) == 1)
    check("no telegram call attempted", len(fake.telegram_posts) == 0)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_full_payload_inserts_and_alerts()
    test_dedup_within_window()
    test_different_signature_alerts_again()
    test_malformed_payloads_never_500()
    test_no_telegram_creds_is_a_silent_noop()

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)
