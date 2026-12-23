"""The /session-feedback double-submit lock: closes the gap between the "rated in the last
hour?" lookup and the insert so a double-submit can't slip two rows in. Offline-mock shape like
test_chat_shares.py/test_rate_limits.py -- Supabase is an httpx.MockTransport, and Redis is a
small in-process fake standing in for redis.asyncio.Redis, nothing here ever reaches a real
Supabase project or a real Redis.

Checks:
1. Unit-level, against the lock helpers directly (server._acquire_session_feedback_lock /
   _release_session_feedback_lock), with a fake Redis assigned to server.redis_client:
   a. First acquire for a user succeeds (gets a token); a second acquire for the SAME user while
      the first lock is still held is rejected (None) -- the actual SET NX behavior, not the
      in-process fallback.
   b. Release (the correct token) deletes the key, so a later acquire for that user succeeds again.
   c. Release with a stale/wrong token (simulating a lock that outlived its own TTL and was
      re-acquired by someone else) does NOT delete the current holder's key -- compare-and-delete.
   d. Locks are per user_id: two different users can each hold their own lock at once.
   e. Redis raising on SET (down) fails open to the in-process set -- acquire still works, and a
      concurrent in-process hold for the same user is still honored.
   f. Redis raising on the unlock script (down between acquire and release) does not raise -- the
      key is simply left to expire on its own TTL.
2. Endpoint-level, through POST /session-feedback (Redis absent, i.e. the in-process fallback
   path, same as every other in-memory-fallback test in this repo since REDIS_URL is unset in
   tests): a call already marked in-flight in the fallback set is rejected with 429, and a normal
   call leaves the fallback set empty again afterwards (the lock was released).

Run with: python test_session_feedback_lock.py
"""
import asyncio
import json
import os
import sys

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


class FakeRedisLock:
    """Minimal async stand-in for the two operations the session-feedback lock actually uses:
    SET NX EX and the compare-and-delete unlock script. Enough to exercise the real Redis code
    path (distinct from the in-process fallback), including a genuine held-lock rejection and a
    stale-token release that must not touch someone else's current lock."""

    def __init__(self):
        self.store = {}  # key -> value
        self.set_calls = 0
        self.eval_calls = 0
        self.raise_on_set = False
        self.raise_on_eval = False

    async def set(self, key, value, nx=False, ex=None):
        self.set_calls += 1
        if self.raise_on_set:
            raise ConnectionError("fake redis down")
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def eval(self, script, numkeys, key, token):
        self.eval_calls += 1
        if self.raise_on_eval:
            raise ConnectionError("fake redis down")
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0


def reset_redis_state():
    server.redis_client = None
    server._redis_consecutive_failures = 0
    server._redis_breaker_open_until = 0.0
    server._session_feedback_inflight.clear()


def make_fake_redis():
    """Resets every bit of shared Redis/fallback state and installs a fresh FakeRedisLock --
    the single setup path used by both the pytest fixture and the __main__ runner below."""
    reset_redis_state()
    fr = FakeRedisLock()
    server.redis_client = fr
    return fr


@pytest.fixture
def fake_redis():
    before = len(_failed)
    fr = make_fake_redis()
    yield fr
    reset_redis_state()
    assert_no_new_check_failures(_failed, before)


def test_second_acquire_for_same_user_rejected(fake_redis):
    print("\n# a second acquire for the SAME user while the lock is held is rejected (real SET NX, not the fallback)")
    token1 = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    check("first acquire succeeds with a token", bool(token1) and token1 != "memory", token1)
    token2 = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    check("second concurrent acquire for the same user is rejected", token2 is None, token2)
    check("the SET NX call actually went to Redis, not the in-process set", fake_redis.set_calls == 2, fake_redis.set_calls)
    check("no in-process fallback was used", UID_A not in server._session_feedback_inflight)


def test_release_then_reacquire_succeeds(fake_redis):
    print("\n# releasing with the correct token frees the lock for a later acquire")
    token1 = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    asyncio.run(server._release_session_feedback_lock(UID_A, token1))
    key = server._REDIS_SESSION_FEEDBACK_LOCK_PREFIX + UID_A
    check("key removed from the fake store", key not in fake_redis.store, fake_redis.store)
    token2 = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    check("re-acquiring after release succeeds", bool(token2) and token2 != "memory", token2)


def test_stale_token_release_does_not_delete_current_lock(fake_redis):
    print("\n# releasing with a stale/wrong token never deletes someone else's current lock (compare-and-delete)")
    token1 = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    # Simulate token1's own lock having outlived its TTL and a second request having since
    # legitimately re-acquired it with a fresh token -- token1 is now stale.
    key = server._REDIS_SESSION_FEEDBACK_LOCK_PREFIX + UID_A
    fake_redis.store[key] = "someone-elses-fresh-token"
    asyncio.run(server._release_session_feedback_lock(UID_A, token1))
    check("the current (different) holder's key is still there, untouched", fake_redis.store.get(key) == "someone-elses-fresh-token", fake_redis.store)


def test_locks_are_per_user(fake_redis):
    print("\n# locks are keyed by user_id -- two different users can each hold their own at once")
    token_a = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    token_b = asyncio.run(server._acquire_session_feedback_lock(UID_B))
    check("both acquires succeed independently", bool(token_a) and bool(token_b), (token_a, token_b))
    token_a_second = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    check("A's second acquire is still rejected regardless of B's lock", token_a_second is None, token_a_second)


def test_redis_down_on_acquire_fails_open_to_memory(fake_redis):
    print("\n# Redis raising on SET fails open to the in-process fallback -- never a crash, never an unconditional allow")
    fake_redis.raise_on_set = True
    token1 = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    check("acquire still succeeds via the in-process fallback", token1 == "memory", token1)
    check("the fallback set now holds this user", UID_A in server._session_feedback_inflight)
    token2 = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    check("a concurrent acquire for the same user is still rejected by the fallback", token2 is None, token2)
    asyncio.run(server._release_session_feedback_lock(UID_A, token1))
    check("release clears the fallback entry", UID_A not in server._session_feedback_inflight)


def test_redis_down_on_release_does_not_raise(fake_redis):
    print("\n# Redis going down between acquire and release never raises -- the key just expires on its own TTL")
    token1 = asyncio.run(server._acquire_session_feedback_lock(UID_A))
    fake_redis.raise_on_eval = True
    try:
        asyncio.run(server._release_session_feedback_lock(UID_A, token1))
        check("release completed without raising", True)
    except Exception as e:
        check("release completed without raising", False, f"{type(e).__name__}: {e}")


# ---------------- Endpoint-level, in-process fallback path (REDIS_URL unset in tests) ----------------

class FakeSupabase:
    def __init__(self):
        self.rows = []
        self.insert_calls = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if path == "/auth/v1/user":
            authz = request.headers.get("authorization", "")
            uid = TOKENS.get(authz[7:]) if authz.lower().startswith("bearer ") else None
            return httpx.Response(200, json={"id": uid}) if uid else httpx.Response(401, json={})
        if path == "/rest/v1/session_feedback":
            if method == "GET":
                return httpx.Response(200, json=[])  # never "already rated recently" for this test
            if method == "POST":
                body = json.loads(request.content)
                row = {"id": "fb-1", "created_at": "2026-12-23T00:00:00+00:00", **body}
                self.rows.append(row)
                self.insert_calls += 1
                return httpx.Response(201, json=[row])
        return httpx.Response(404, json={"message": "not found"})


def make_fake_supabase(handler=None):
    """Resets Redis/fallback state and rate buckets, and points server.async_client at a fresh
    FakeSupabase (or a custom handler, for the insert-failure test) -- single setup path used by
    both the pytest fixture and the __main__ runner below."""
    reset_redis_state()
    fs = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler or fs.handle))
    server._rate_buckets.clear()
    server._rate_windows.clear()
    return fs


@pytest.fixture
def fake_supabase():
    before = len(_failed)
    fs = make_fake_supabase()
    yield fs
    reset_redis_state()
    assert_no_new_check_failures(_failed, before)


def test_endpoint_rejects_already_inflight_user(fake_supabase):
    print("\n# a user already marked in-flight (fallback set) gets 429, no second insert")
    server._session_feedback_inflight.add(UID_A)
    tc = TestClient(server.app)
    r = tc.post("/session-feedback", json={"rating": "good"}, headers={"Authorization": "Bearer token-a"})
    check("already-inflight -> 429", r.status_code == 429, r.text)
    check("no insert happened", fake_supabase.insert_calls == 0, fake_supabase.insert_calls)


def test_endpoint_releases_lock_after_success(fake_supabase):
    print("\n# a normal successful call releases the fallback lock afterwards (not left held forever)")
    tc = TestClient(server.app)
    r = tc.post("/session-feedback", json={"rating": "good"}, headers={"Authorization": "Bearer token-a"})
    check("call succeeds", r.status_code == 200, r.text)
    check("lock released -- fallback set no longer holds this user", UID_A not in server._session_feedback_inflight)


def test_endpoint_releases_lock_after_db_error(fake_supabase):
    print("\n# the lock is released even when the DB insert fails (finally-block release)")
    def handle_with_insert_failure(request):
        if request.url.path == "/rest/v1/session_feedback" and request.method == "POST":
            return httpx.Response(500, json={"message": "boom"})
        return fake_supabase.handle(request)
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(handle_with_insert_failure))
    tc = TestClient(server.app)
    r = tc.post("/session-feedback", json={"rating": "good"}, headers={"Authorization": "Bearer token-a"})
    check("insert failure surfaces as 502, not a crash", r.status_code == 502, r.text)
    check("lock still released despite the failure", UID_A not in server._session_feedback_inflight)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")

    test_second_acquire_for_same_user_rejected(make_fake_redis())
    test_release_then_reacquire_succeeds(make_fake_redis())
    test_stale_token_release_does_not_delete_current_lock(make_fake_redis())
    test_locks_are_per_user(make_fake_redis())
    test_redis_down_on_acquire_fails_open_to_memory(make_fake_redis())
    test_redis_down_on_release_does_not_raise(make_fake_redis())

    test_endpoint_rejects_already_inflight_user(make_fake_supabase())
    test_endpoint_releases_lock_after_success(make_fake_supabase())
    _fs = make_fake_supabase()
    test_endpoint_releases_lock_after_db_error(_fs)
    reset_redis_state()

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
