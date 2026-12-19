"""GET /chats/sync (cross-device chat list polling): offline-mock shape like test_me_settings.py --
Supabase is an httpx.MockTransport, nothing here ever reaches the real Supabase project.

Checks:
1. Logged out -> 401.
2. One GET to /rest/v1/chats per call (the "one indexed query by user_id").
3. Unchanged state + matching If-None-Match -> 304, no body.
4. A new message (updated_at bumped by the DB trigger) changes the token: stale If-None-Match no
   longer matches, chat.updated_at reflects it.
5. A rename (same trigger) changes the token the same way.
6. A delete changes chat_count and, when that chat_id is the one asked about, chat becomes null.
7. Never calls log_token_usage or enforce_daily_budget -- polling never costs quota.

Run with: python test_chats_sync.py
"""
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx
import pytest
import server
from conftest import assert_no_new_check_failures
from fastapi.testclient import TestClient

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


UID_A = "aaaaaaaa-0000-4000-8000-00000000000a"
UID_B = "bbbbbbbb-0000-4000-8000-00000000000b"
TOKENS = {"token-a": UID_A, "token-b": UID_B}
CHAT_1 = "11111111-1111-4111-8111-111111111111"
CHAT_2 = "22222222-2222-4222-8222-222222222222"


class FakeSupabase:
    def __init__(self):
        self.rows = {}  # chat_id -> {"id":, "user_id":, "updated_at":}
        self.chats_get_calls = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/auth/v1/user":
            uid = TOKENS.get(request.headers.get("authorization", "")[7:])
            return httpx.Response(200, json={"id": uid}) if uid else httpx.Response(401, json={})
        if path == "/rest/v1/chats" and request.method == "GET":
            self.chats_get_calls += 1
            params = request.url.params
            user_id = params["user_id"][3:]  # "eq.<value>"
            matches = [{"id": r["id"], "updated_at": r["updated_at"]} for r in self.rows.values() if r["user_id"] == user_id]
            matches.sort(key=lambda r: r["updated_at"], reverse=True)
            return httpx.Response(200, json=matches)
        return httpx.Response(200, json=[])


# pytest-only: lets these same test_ functions (written for, and still runnable via, `python
# test_chats_sync.py`'s __main__ below) also run under plain `pytest`, without changing the
# tests or __main__ themselves.
@pytest.fixture
def fake():
    before = len(_failed)
    f = FakeSupabase()
    yield f
    assert_no_new_check_failures(_failed, before)


@pytest.fixture
def client(fake):
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server._rate_buckets.clear()
    server._rate_windows.clear()
    return TestClient(server.app)


def auth(token):
    return {"Authorization": f"Bearer {token}", "X-Real-IP": "203.0.113.50"}


def seed(fake):
    fake.rows.clear()
    fake.rows[CHAT_1] = {"id": CHAT_1, "user_id": UID_A, "updated_at": "2026-11-29T10:00:00+00:00"}
    fake.rows[CHAT_2] = {"id": CHAT_2, "user_id": UID_A, "updated_at": "2026-11-29T09:00:00+00:00"}


def test_logged_out(client):
    print("\n# logged out")
    r = client.get("/chats/sync")
    check("no token -> 401", r.status_code == 401, r.text)
    r = client.get("/chats/sync", headers={"Authorization": "Bearer junk"})
    check("invalid token -> 401", r.status_code == 401, r.text)


def test_single_query_and_fields(client, fake):
    print("\n# fields returned, one query per call")
    seed(fake)
    before = fake.chats_get_calls
    r = client.get("/chats/sync", params={"chat_id": CHAT_1}, headers=auth("token-a"))
    check("200 OK", r.status_code == 200, r.text)
    check("exactly one GET to chats per call", fake.chats_get_calls - before == 1, fake.chats_get_calls - before)
    data = r.json()
    check("latest_updated_at is chat 1's (the newer one), chat_count is 2, chat matches the query param",
          data == {"latest_updated_at": "2026-11-29T10:00:00+00:00", "chat_count": 2,
                    "chat": {"id": CHAT_1, "updated_at": "2026-11-29T10:00:00+00:00"}}, data)
    r2 = client.get("/chats/sync", headers=auth("token-a"))
    check("no chat_id -> chat is null", r2.json()["chat"] is None, r2.json())


def test_etag_304(client, fake):
    print("\n# unchanged state + matching If-None-Match -> 304, no body")
    seed(fake)
    r1 = client.get("/chats/sync", headers=auth("token-a"))
    etag = r1.headers.get("etag")
    check("first call returns an ETag", bool(etag), dict(r1.headers))
    r2 = client.get("/chats/sync", headers={**auth("token-a"), "If-None-Match": etag})
    check("second call, nothing changed -> 304 with no body", r2.status_code == 304 and r2.content == b"", (r2.status_code, r2.content))
    check("304 still carries the same ETag", r2.headers.get("etag") == etag, dict(r2.headers))
    return etag


def test_new_message_changes_token(client, fake):
    print("\n# a new message (trigger bumps updated_at) changes the token")
    seed(fake)
    stale_etag = client.get("/chats/sync", headers=auth("token-a")).headers.get("etag")
    fake.rows[CHAT_2]["updated_at"] = "2026-11-29T11:00:00+00:00"  # chat 2 got a new message, now the newest
    r = client.get("/chats/sync", headers={**auth("token-a"), "If-None-Match": stale_etag})
    check("stale If-None-Match no longer matches -> 200, not 304", r.status_code == 200, r.status_code)
    check("latest_updated_at now reflects chat 2's new message", r.json()["latest_updated_at"] == "2026-11-29T11:00:00+00:00", r.json())
    check("new ETag differs from the stale one", r.headers.get("etag") != stale_etag)


def test_rename_changes_token(client, fake):
    print("\n# a rename (same trigger) changes the token the same way")
    seed(fake)
    stale_etag = client.get("/chats/sync", params={"chat_id": CHAT_1}, headers=auth("token-a")).headers.get("etag")
    fake.rows[CHAT_1]["updated_at"] = "2026-11-29T12:00:00+00:00"  # chat 1 renamed
    r = client.get("/chats/sync", params={"chat_id": CHAT_1}, headers={**auth("token-a"), "If-None-Match": stale_etag})
    check("rename -> 200, not 304", r.status_code == 200, r.status_code)
    check("the requested chat's own updated_at reflects the rename", r.json()["chat"]["updated_at"] == "2026-11-29T12:00:00+00:00", r.json())
    check("new ETag differs from the stale one", r.headers.get("etag") != stale_etag)


def test_delete_changes_token(client, fake):
    print("\n# a delete drops the count and nulls out that chat_id")
    seed(fake)
    before = client.get("/chats/sync", params={"chat_id": CHAT_2}, headers=auth("token-a")).json()
    check("chat 2 present before delete", before["chat"] is not None and before["chat_count"] == 2, before)
    del fake.rows[CHAT_2]
    after = client.get("/chats/sync", params={"chat_id": CHAT_2}, headers=auth("token-a")).json()
    check("chat_count drops to 1", after["chat_count"] == 1, after)
    check("the deleted chat_id comes back null", after["chat"] is None, after)
    check("latest_updated_at now the only remaining chat's", after["latest_updated_at"] == "2026-11-29T10:00:00+00:00", after)


def test_cross_user_isolation(client, fake):
    print("\n# one student's chats never leak into another's count/token")
    seed(fake)
    a = client.get("/chats/sync", headers=auth("token-a")).json()
    b = client.get("/chats/sync", headers=auth("token-b")).json()
    check("user B (no chats) sees count 0 and no latest_updated_at", b == {"latest_updated_at": None, "chat_count": 0, "chat": None}, b)
    check("user A unaffected by B's empty request", a["chat_count"] == 2, a)


def test_not_counted_toward_usage(client, fake):
    print("\n# polling never touches usage/doubt budget")
    seed(fake)
    usage_calls = []
    budget_calls = []
    original_log, original_budget = server.log_token_usage, server.enforce_daily_budget
    server.log_token_usage = lambda *a, **kw: usage_calls.append((a, kw))
    server.enforce_daily_budget = lambda *a, **kw: budget_calls.append((a, kw))
    try:
        codes = [client.get("/chats/sync", headers=auth("token-a")).status_code for _ in range(10)]
        check("10 polls all succeed", codes == [200] * 10, codes)
        check("log_token_usage never called", usage_calls == [], usage_calls)
        check("enforce_daily_budget never called", budget_calls == [], budget_calls)
    finally:
        server.log_token_usage, server.enforce_daily_budget = original_log, original_budget


def test_generous_rate_limit_not_shared_with_chat(client):
    print("\n# /chats/sync has its own generous, separate rate limit")
    found = {}
    for route in server.app.routes:
        if not getattr(route, "dependant", None):
            continue
        for dep in route.dependant.dependencies:
            spec = getattr(dep.call, "rate_limit_spec", None)
            if spec:
                for method in route.methods:
                    found[(method, route.path)] = spec
    sync_spec = found.get(("GET", "/chats/sync"))
    chat_spec = found.get(("POST", "/chat"))
    check("/chats/sync is rate-limited by account, well above normal polling cadence (>=60/min)",
          sync_spec is not None and sync_spec[2] == "account" and sync_spec[0] >= 60, sync_spec)
    check("/chats/sync's bucket is keyed on its own path, separate from /chat's", sync_spec != chat_spec, (sync_spec, chat_spec))


if __name__ == "__main__":
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)
    server._rate_buckets.clear()
    server._rate_windows.clear()
    test_logged_out(tc)
    test_single_query_and_fields(tc, fake)
    test_etag_304(tc, fake)
    test_new_message_changes_token(tc, fake)
    test_rename_changes_token(tc, fake)
    test_delete_changes_token(tc, fake)
    test_cross_user_isolation(tc, fake)
    test_not_counted_toward_usage(tc, fake)
    test_generous_rate_limit_not_shared_with_chat(tc)
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
