"""Shared Redis cache for the verified-token lookup (_get_verified_user_id / _get_verified_identity
-> _verify_token_identity in server.py). Nearly every budget/plan/device-sensitive route depends
on one of the first two -- each call used to mean a real GET /auth/v1/user round trip to
Supabase's own Auth server, for a result that can't change during a token's own lifetime. Caching
it for a short, fixed 60-second window (keyed on a SHA-256 hash of the token, never the raw
token) turns most repeat calls into a single Redis GET.

Offline-mock shape like test_plan_cache.py: Supabase is a small duck-typed fake, Redis is a small
in-process fake standing in for redis.asyncio.Redis -- nothing here ever reaches a real Supabase
project or a real Redis.

Checks:
1. A cache miss calls /auth/v1/user and stores the result with ex=_TOKEN_VERIFY_CACHE_TTL_SECONDS;
   a second call for the same token is served from the cache (zero extra /auth/v1/user calls).
2. The cached value holds only {id, email} -- never the raw token -- and the Redis KEY itself is
   a sha256 hash of the token, never the token in the clear.
3. Two different tokens (even for different users) are cached independently.
4. A token that FAILS verification (wrong/garbage, or Supabase's own endpoint down) is never
   cached -- the next call for that same token re-checks for real every time.
5. Redis raising on GET/SET falls back to / doesn't block the real check -- never raises.
6. Redis unset entirely (REDIS_URL unset, the default) behaves exactly like before this change:
   every call re-verifies against Supabase, nothing cached.
7. Admin/contractor auth never touches this cache at all -- verify_admin and
   verify_contractor_pdf_review authenticate purely via X-Admin-Key, and CONTRACTOR_PDF_KEY still
   gets a flat 401 against an admin-gated endpoint regardless of any entry in this cache.
8. POST /session/logout and POST /account/delete both wipe the calling token's own cached
   identity immediately after they succeed.
9. _get_verified_identity (id + email) shares the exact same cache as _get_verified_user_id (id
   only) -- a call through either one satisfies a later call through the other, no second lookup.

Run with: python test_token_verify_cache.py
"""
import asyncio
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


UID_A = "aaaaaaaa-0000-4000-8000-00000000000a"
UID_B = "bbbbbbbb-0000-4000-8000-00000000000b"
EMAIL_A = "a@example.com"
EMAIL_B = "b@example.com"
TOKENS = {"token-a": (UID_A, EMAIL_A), "token-b": (UID_B, EMAIL_B)}
AUTH_A = {"Authorization": "Bearer token-a"}
ADMIN_KEY = "test-admin-token-cache-key"
CONTRACTOR_KEY = "test-contractor-token-cache-key"


# ---------------- Fake Redis: just get/set/delete ----------------

class FakeRedis:
    def __init__(self):
        self.store = {}
        self.get_calls = 0
        self.set_calls = 0
        self.delete_calls = 0
        self.last_ex = None
        self.raise_on_get = False
        self.raise_on_set = False

    async def get(self, key):
        self.get_calls += 1
        if self.raise_on_get:
            raise ConnectionError("fake redis down")
        return self.store.get(key)

    async def set(self, key, value, ex=None, **kw):
        self.set_calls += 1
        self.last_ex = ex
        if self.raise_on_set:
            raise ConnectionError("fake redis down")
        self.store[key] = value
        return True

    async def delete(self, key):
        self.delete_calls += 1
        existed = key in self.store
        self.store.pop(key, None)
        return 1 if existed else 0


# ---------------- Fake Supabase ----------------

class FakeResp:
    def __init__(self, status_code=200, data=None, headers=None):
        self.status_code = status_code
        self._data = data if data is not None else []
        self.headers = headers or {}
        self.text = "" if status_code < 400 else json.dumps({"message": "boom"})

    def json(self):
        return self._data


def _table(url):
    return str(url).split("/rest/v1/")[-1].split("?")[0]


class FakeSupabase:
    def __init__(self):
        self.auth_calls = 0
        self.deleted_tables = []

    async def get(self, url, headers=None, params=None, **kw):
        url_s = str(url)
        if url_s.endswith("/auth/v1/user"):
            self.auth_calls += 1
            authz = (headers or {}).get("Authorization", "")
            tok = authz[7:] if authz.lower().startswith("bearer ") else None
            hit = TOKENS.get(tok)
            return FakeResp(200, {"id": hit[0], "email": hit[1]}) if hit else FakeResp(401, {})
        table = _table(url_s)
        if table == "user_plan":
            return FakeResp(200, [])
        return FakeResp(200, [])

    async def post(self, url, headers=None, json=None, params=None, **kw):
        if "/storage/v1/object/list/" in str(url):
            return FakeResp(200, [])
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        table = _table(str(url))
        if table == "active_sessions":
            return FakeResp(200, [{"device_id": (params or {}).get("device_id", "").split("eq.")[-1]}])
        return FakeResp(200, [], headers={"content-range": "*/0"})

    async def delete(self, url, headers=None, params=None, **kw):
        table = _table(str(url))
        self.deleted_tables.append(table)
        return FakeResp(200, [], headers={"content-range": "*/1"})

    async def request(self, method, url, headers=None, json=None, **kw):
        return FakeResp(200, [])


def reset_state():
    server.redis_client = None
    server._redis_consecutive_failures = 0
    server._redis_breaker_open_until = 0.0
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._admin_login_attempts.clear()


def make(with_redis=True):
    reset_state()
    fs = FakeSupabase()
    server.async_client = fs
    fr = None
    if with_redis:
        fr = FakeRedis()
        server.redis_client = fr
    return fs, fr


@pytest.fixture
def cache_env():
    before = len(_failed)
    fs, fr = make()
    yield fs, fr
    reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 1. miss then hit ----------------

def test_miss_then_hit(cache_env):
    print("\n# [1] a miss verifies against Supabase and caches; a repeat call hits, zero extra calls")
    fs, fr = cache_env
    uid1 = asyncio.run(server._get_verified_user_id("Bearer token-a"))
    check("first call returns the real user id", uid1 == UID_A, uid1)
    check("exactly one /auth/v1/user call (miss)", fs.auth_calls == 1, fs.auth_calls)

    uid2 = asyncio.run(server._get_verified_user_id("Bearer token-a"))
    check("second call still correct", uid2 == UID_A, uid2)
    check("still exactly one /auth/v1/user call (served from cache)", fs.auth_calls == 1, fs.auth_calls)
    check("stored with exactly the configured TTL", fr.last_ex == server._TOKEN_VERIFY_CACHE_TTL_SECONDS, fr.last_ex)


# ---------------- 2. never stores the raw token ----------------

def test_never_stores_raw_token(cache_env):
    print("\n# [2] the Redis KEY is a hash of the token (never the token itself); the cached VALUE holds only id+email")
    fs, fr = cache_env
    asyncio.run(server._get_verified_identity("Bearer token-a"))
    check("exactly one key was written", len(fr.store) == 1, fr.store)
    key = next(iter(fr.store))
    check("the raw token never appears as (part of) the cache key", "token-a" not in key, key)
    check("the key matches sha256(token), prefixed", key == server._TOKEN_VERIFY_CACHE_KEY_PREFIX + hashlib.sha256(b"token-a").hexdigest(), key)
    value = json.loads(fr.store[key])
    check("the cached value is exactly {id, email}, nothing else", value == {"id": UID_A, "email": EMAIL_A}, value)
    check("the raw token never appears anywhere in the cached value either", "token-a" not in json.dumps(value))


# ---------------- 3. per-token isolation ----------------

def test_tokens_cached_independently(cache_env):
    print("\n# [3] two different tokens (different users) cache independently")
    fs, fr = cache_env
    uid_a = asyncio.run(server._get_verified_user_id("Bearer token-a"))
    uid_b = asyncio.run(server._get_verified_user_id("Bearer token-b"))
    check("token-a resolves to its own user", uid_a == UID_A, uid_a)
    check("token-b resolves to its own user, not A's", uid_b == UID_B, uid_b)
    check("two separate /auth/v1/user calls (no cross-token cache hit)", fs.auth_calls == 2, fs.auth_calls)

    asyncio.run(server._get_verified_user_id("Bearer token-a"))
    asyncio.run(server._get_verified_user_id("Bearer token-b"))
    check("no new calls -- both served from their own cache entry", fs.auth_calls == 2, fs.auth_calls)


# ---------------- 4. a failed verification is never cached ----------------

def test_failed_verification_never_cached(cache_env):
    print("\n# [4] an invalid/unverifiable token is never cached -- every call re-checks for real")
    fs, fr = cache_env
    for i in range(3):
        uid = asyncio.run(server._get_verified_user_id("Bearer not-a-real-token"))
        check(f"call {i + 1}: empty id for a bad token", uid == "", uid)
    check("every call re-verified against Supabase (nothing cached)", fs.auth_calls == 3, fs.auth_calls)
    check("nothing at all was ever stored in Redis", fr.store == {}, fr.store)

    # Also true for no-header-at-all and malformed-header cases -- never even reach Supabase.
    check("no header -> empty, no Supabase call", asyncio.run(server._get_verified_user_id(None)) == "" and fs.auth_calls == 3)
    check("malformed header -> empty, no Supabase call", asyncio.run(server._get_verified_user_id("not-bearer x")) == "" and fs.auth_calls == 3)


# ---------------- 5. fail open on Redis errors ----------------

def test_redis_down_on_get_falls_back(cache_env):
    print("\n# [5a] Redis raising on GET falls back to the real check -- never raises, still correct")
    fs, fr = cache_env
    fr.raise_on_get = True
    uid = asyncio.run(server._get_verified_user_id("Bearer token-a"))
    check("still returns the correct user id", uid == UID_A, uid)
    check("fell through to Supabase", fs.auth_calls == 1, fs.auth_calls)
    uid2 = asyncio.run(server._get_verified_user_id("Bearer token-a"))
    check("still correct on a second call", uid2 == UID_A, uid2)
    check("every call hits Supabase while Redis GET keeps failing", fs.auth_calls == 2, fs.auth_calls)


def test_redis_down_on_set_does_not_raise(cache_env):
    print("\n# [5b] Redis raising on SET doesn't raise -- result still correct, just not cached")
    fs, fr = cache_env
    fr.raise_on_set = True
    uid = asyncio.run(server._get_verified_user_id("Bearer token-a"))
    check("still returns the correct user id", uid == UID_A, uid)
    check("Supabase was queried", fs.auth_calls == 1, fs.auth_calls)
    check("nothing got cached (the SET failed)", fr.store == {}, fr.store)
    uid2 = asyncio.run(server._get_verified_user_id("Bearer token-a"))
    check("next call re-verifies (nothing to hit)", fs.auth_calls == 2, fs.auth_calls)


# ---------------- 6. Redis unset entirely ----------------

def test_redis_unconfigured_matches_old_behavior():
    print("\n# [6] Redis unset entirely (REDIS_URL unset, the default) behaves exactly like before this change")
    before = len(_failed)
    fs, _ = make(with_redis=False)
    try:
        for i in range(3):
            uid = asyncio.run(server._get_verified_user_id("Bearer token-a"))
            check(f"call {i + 1}: still correct with no Redis configured", uid == UID_A, uid)
        check("every call verified against Supabase (no caching at all without Redis)", fs.auth_calls == 3, fs.auth_calls)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 7. admin/contractor auth never touches this cache ----------------

def test_admin_and_contractor_auth_bypass_token_cache():
    print("\n# [7] verify_admin/verify_contractor_pdf_review authenticate via X-Admin-Key only;")
    print("#     CONTRACTOR_PDF_KEY still 401s on an admin-gated endpoint")
    before = len(_failed)
    make()
    try:
        tc = TestClient(server.app)
        # A real admin key works on an admin endpoint.
        r = tc.post("/admin/verify", headers={"X-Admin-Key": ADMIN_KEY})
        check("real admin key is accepted on an admin endpoint", r.status_code == 200, (r.status_code, r.text[:200]))
        # The contractor's own, DIFFERENT key must still be refused there -- this cache adds no
        # new way for a contractor key (or anything else) to pass as an admin.
        r2 = tc.post("/admin/verify", headers={"X-Admin-Key": CONTRACTOR_KEY})
        check("CONTRACTOR_PDF_KEY still gets a flat 401 on an admin endpoint", r2.status_code == 401, r2.status_code)
        # The token cache was never even touched by either call (both are X-Admin-Key, not Bearer).
        check("the token cache is completely empty after both admin calls", server.redis_client.store == {}, server.redis_client.store)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 8. wipe on logout / account delete ----------------

def test_session_logout_wipes_own_token_cache():
    print("\n# [8a] POST /session/logout wipes the CALLING token's own cached identity")
    before = len(_failed)
    make()
    try:
        asyncio.run(server._get_verified_user_id("Bearer token-a"))  # prime the cache
        key = server._token_cache_key("token-a")
        check("cache primed", key in server.redis_client.store, server.redis_client.store)

        tc = TestClient(server.app)
        r = tc.post("/session/logout", json={"user_id": UID_A, "target_device_id": "dev-1"}, headers=AUTH_A)
        check("logout succeeds", r.status_code == 200 and r.json().get("status") == "ok", r.text)
        check("the caller's own cached identity is gone immediately after logout", key not in server.redis_client.store, server.redis_client.store)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_account_delete_wipes_own_token_cache():
    print("\n# [8b] POST /account/delete wipes the deleted account's own cached token identity")
    before = len(_failed)
    make()
    try:
        server.SUPABASE_SERVICE_KEY = "test-dummy-service-key-token-cache"  # pragma: allowlist secret
        asyncio.run(server._get_verified_user_id("Bearer token-a"))
        key = server._token_cache_key("token-a")
        check("cache primed", key in server.redis_client.store, server.redis_client.store)

        tc = TestClient(server.app)
        r = tc.post("/account/delete", json={"confirm": "DELETE"}, headers=AUTH_A)
        check("delete succeeds", r.status_code == 200 and r.json() == {"deleted": True}, r.text)
        check("the deleted account's own cached token identity is gone", key not in server.redis_client.store, server.redis_client.store)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 9. _get_verified_user_id and _get_verified_identity share one cache ----------------

def test_user_id_and_identity_share_the_same_cache_entry(cache_env):
    print("\n# [9] a call through either lookup satisfies a later call through the other")
    fs, fr = cache_env
    uid = asyncio.run(server._get_verified_user_id("Bearer token-a"))
    check("user-id-only lookup works", uid == UID_A, uid)
    check("one Supabase call so far", fs.auth_calls == 1, fs.auth_calls)

    identity = asyncio.run(server._get_verified_identity("Bearer token-a"))
    check("identity lookup returns id + email, served from the SAME cache entry", identity == {"id": UID_A, "email": EMAIL_A}, identity)
    check("no new Supabase call -- the id-only lookup already primed this token's entry", fs.auth_calls == 1, fs.auth_calls)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for fn, needs_env in (
        (test_miss_then_hit, True), (test_never_stores_raw_token, True),
        (test_tokens_cached_independently, True), (test_failed_verification_never_cached, True),
        (test_redis_down_on_get_falls_back, True), (test_redis_down_on_set_does_not_raise, True),
        (test_redis_unconfigured_matches_old_behavior, False),
        (test_admin_and_contractor_auth_bypass_token_cache, False),
        (test_session_logout_wipes_own_token_cache, False),
        (test_account_delete_wipes_own_token_cache, False),
        (test_user_id_and_identity_share_the_same_cache_entry, True),
    ):
        if needs_env:
            before = len(_failed)
            fs, fr = make()
            try:
                fn((fs, fr))
            finally:
                reset_state()
            assert_no_new_check_failures(_failed, before)
        else:
            fn()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
