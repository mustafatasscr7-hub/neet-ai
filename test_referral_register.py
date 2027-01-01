"""POST /referral/register takes the referred account from the login token, never the body.

Also covers two additions: the referred account must have signed up within the last
REFERRAL_SIGNUP_WINDOW_MINUTES (30) minutes -- closing the gap where a crafted ?ref= link could
tie an old, established account to a code well after signup -- and the new rate_limit (per
account) on this route, /referral/my-code and /referral/status.

Run with: python test_referral_register.py
Plain pass/fail harness like test_client_ip.py. Fully offline: Supabase is an httpx.MockTransport
holding user_referral_codes and a referrals table with referred_id UNIQUE (409 on a second row),
plus GoTrue's per-user admin lookup (/auth/v1/admin/users/{id}) for the signup-age check.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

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


UID_A = "aaaaaaaa-0000-4000-8000-00000000000a"   # new student
UID_B = "bbbbbbbb-0000-4000-8000-00000000000b"   # someone else, never logged in here
UID_R = "cccccccc-0000-4000-8000-00000000000c"   # referrer
TOKENS = {"token-a": UID_A, "token-r": UID_R}
CODES = {"7K4XPQR": UID_R, "AAAA222": UID_A}


class FakeSupabase:
    """created_at: user_id -> ISO timestamp string, for the /auth/v1/admin/users/{id} signup-age
    lookup (_account_created_at). A user_id with no entry 404s -- the "lookup failed" case,
    which the real code treats as fail-open (never blocks a referral on its own failure)."""
    def __init__(self, created_at=None):
        self.referrals = []
        self.created_at = dict(created_at or {})

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/auth/v1/user":
            uid = TOKENS.get(request.headers.get("authorization", "")[7:])
            return httpx.Response(200, json={"id": uid}) if uid else httpx.Response(401, json={})
        if path.startswith("/auth/v1/admin/users/"):
            uid = path.rsplit("/", 1)[-1]
            if uid in self.created_at:
                return httpx.Response(200, json={"id": uid, "created_at": self.created_at[uid]})
            return httpx.Response(404, json={})
        if path == "/rest/v1/user_referral_codes":
            params = request.url.params
            if "user_id" in params:
                # /referral/my-code and /referral/status look this up by user_id, not by code.
                target = params["user_id"][3:]  # "eq.<uid>"
                for code, owner in CODES.items():
                    if owner == target:
                        return httpx.Response(200, json=[{"code": code}])
                return httpx.Response(200, json=[])
            uid = CODES.get(params["code"][3:])
            return httpx.Response(200, json=[{"user_id": uid}] if uid else [])
        if path == "/rest/v1/referrals" and request.method == "POST":
            row = json.loads(request.content)
            if any(r["referred_id"] == row["referred_id"] for r in self.referrals):
                return httpx.Response(409, json={"code": "23505"})
            self.referrals.append(row)
            return httpx.Response(201, json=[row])
        return httpx.Response(200, json=[])


def register(client, body, token=None):
    headers = {"X-Real-IP": "203.0.113.10"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/referral/register", json=body, headers=headers)


def _iso_minutes_ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _reset_rate_state():
    # The new per-account rate_limit on these three routes is backed by the in-memory fallback
    # here (no Redis configured in these tests) -- module-level state that outlives any single
    # test function, so every test clears it first rather than risk a stale 429 from an earlier
    # test's calls against the same UID constants. Same reset test_rate_limits.py's own reset()
    # does for the same reason.
    server._rate_buckets.clear()
    server._rate_windows.clear()
    server._rate_last_sweep = 0.0


# pytest-only: lets this same test_ function (written for, and still runnable via, `python
# test_referral_register.py`'s __main__ below) also run under plain `pytest`, without changing
# the test or __main__ itself.
@pytest.fixture
def fake():
    before = len(_failed)
    f = FakeSupabase()
    yield f
    assert_no_new_check_failures(_failed, before)


@pytest.fixture
def client(fake):
    _reset_rate_state()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    return TestClient(server.app)


def test_register(client, fake):
    print("\n# /referral/register")
    r = register(client, {"referred_id": UID_A, "referral_code": "7K4XPQR"})
    check("no login token -> 401, nothing stored", r.status_code == 401 and not fake.referrals, f"{r.status_code} {fake.referrals}")
    r = register(client, {"referred_id": UID_A, "referral_code": "7K4XPQR"}, token="forged")
    check("invalid token -> 401", r.status_code == 401 and not fake.referrals)
    r = register(client, {"referred_id": UID_B, "referral_code": " 7k4xpqr "}, token="token-a")
    check("old-client body (with someone else's referred_id) -> success", r.json() == {"success": True}, r.text)
    check("stored against the token's account, not the body's id",
          fake.referrals == [{"referrer_id": UID_R, "referred_id": UID_A, "referral_code": "7K4XPQR"}], str(fake.referrals))
    r = register(client, {"referral_code": "7K4XPQR"}, token="token-a")
    check("already-referred account -> rejected", r.json() == {"error": "This account has already used a referral code"}, r.text)
    r = register(client, {"referral_code": "7K4XPQR"}, token="token-r")
    check("own code -> rejected as self-referral", r.json() == {"error": "You can't refer yourself"}, r.text)
    r = register(client, {"referral_code": "NOPE999"}, token="token-r")
    check("unknown code -> rejected", r.json() == {"error": "Invalid referral code"}, r.text)
    check("only the one valid registration was stored", len(fake.referrals) == 1)


def test_signup_window_allows_a_fresh_account():
    print("\n# An account well inside the 30-minute signup window still registers")
    before = len(_failed)
    _reset_rate_state()
    fake = FakeSupabase(created_at={UID_A: _iso_minutes_ago(5)})
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)
    r = register(tc, {"referral_code": "7K4XPQR"}, token="token-a")
    check("5-minute-old account -> still a clean success", r.status_code == 200 and r.json() == {"success": True}, r.text)
    check("the row was actually stored", fake.referrals == [{"referrer_id": UID_R, "referred_id": UID_A, "referral_code": "7K4XPQR"}], fake.referrals)
    assert_no_new_check_failures(_failed, before)


def test_signup_window_rejects_an_old_account_silently():
    print("\n# An account older than the 30-minute signup window is refused -- quietly, never a 4xx")
    before = len(_failed)
    _reset_rate_state()
    fake = FakeSupabase(created_at={UID_A: _iso_minutes_ago(45)})
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)
    r = register(tc, {"referral_code": "7K4XPQR"}, token="token-a")
    check("45-minute-old account -> still HTTP 200 (a clear, non-error response)", r.status_code == 200, r.status_code)
    check("45-minute-old account -> rejected with a specific message", r.json() == {"error": "Referral codes can only be entered at signup"}, r.text)
    check("nothing was stored for the too-late attempt", not fake.referrals, fake.referrals)
    assert_no_new_check_failures(_failed, before)


def test_signup_window_boundary_is_exclusive():
    print("\n# Exactly at the 30-minute boundary is already too late (> window, not >=)")
    before = len(_failed)
    _reset_rate_state()
    # A hair over 30 minutes (30m 1s) -- avoids a flaky exact-equality race against real now().
    fake = FakeSupabase(created_at={UID_A: (datetime.now(timezone.utc) - timedelta(minutes=30, seconds=1)).isoformat()})
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)
    r = register(tc, {"referral_code": "7K4XPQR"}, token="token-a")
    check("just over 30 minutes old -> rejected", r.json() == {"error": "Referral codes can only be entered at signup"}, r.text)
    assert_no_new_check_failures(_failed, before)


def test_signup_age_lookup_failure_fails_open():
    print("\n# If the signup-age lookup itself fails (unknown to GoTrue), the referral is never blocked because of it")
    before = len(_failed)
    _reset_rate_state()
    fake = FakeSupabase()  # no created_at entry at all -> /auth/v1/admin/users/{id} 404s
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)
    r = register(tc, {"referral_code": "7K4XPQR"}, token="token-a")
    check("unknown created_at -> referral still registers (fail-open, not fail-closed)", r.json() == {"success": True}, r.text)
    assert_no_new_check_failures(_failed, before)


def test_referral_routes_are_rate_limited_per_account():
    print("\n# /referral/register, /referral/my-code and /referral/status are all rate-limited per account")
    before = len(_failed)
    _reset_rate_state()
    fake = FakeSupabase(created_at={UID_A: _iso_minutes_ago(1)})
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)
    auth = {"Authorization": "Bearer token-a", "X-Real-IP": "203.0.113.20"}

    statuses = [tc.post("/referral/register", json={"referral_code": "NOPE999"}, headers=auth).status_code for _ in range(10)]
    check("10 rapid register attempts for one account all go through (limit is 10/hour)", statuses == [200] * 10, statuses)
    eleventh = tc.post("/referral/register", json={"referral_code": "NOPE999"}, headers=auth).status_code
    check("the 11th in the same window is rate-limited (429)", eleventh == 429, eleventh)

    _reset_rate_state()
    statuses = [tc.get("/referral/my-code", headers=auth).status_code for _ in range(30)]
    check("30 rapid my-code reads for one account all go through (limit is 30/min)", statuses == [200] * 30, statuses)
    check("the 31st in the same minute is rate-limited (429)", tc.get("/referral/my-code", headers=auth).status_code == 429)

    _reset_rate_state()
    statuses = [tc.get("/referral/status", headers=auth).status_code for _ in range(30)]
    check("30 rapid status reads for one account all go through (limit is 30/min)", statuses == [200] * 30, statuses)
    check("the 31st in the same minute is rate-limited (429)", tc.get("/referral/status", headers=auth).status_code == 429)
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)  # no `with`: skips startup hooks, nothing here needs them
    test_register(tc, fake)
    test_signup_window_allows_a_fresh_account()
    test_signup_window_rejects_an_old_account_silently()
    test_signup_window_boundary_is_exclusive()
    test_signup_age_lookup_failure_fails_open()
    test_referral_routes_are_rate_limited_per_account()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
