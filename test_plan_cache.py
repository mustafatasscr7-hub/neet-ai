"""Shared Redis plan cache for get_user_plan() -- cuts /chat's/heartbeat's own Supabase round
trips for a value (the plan tier) that only ever changes via an explicit write, never on its own.
Offline-mock shape like test_session_feedback_lock.py/test_chat_plan_lookup_dedup.py: Supabase is
a small duck-typed fake, and Redis is a small in-process fake standing in for redis.asyncio.Redis
-- nothing here ever reaches a real Supabase project or a real Redis.

Checks:
1. A cache miss fetches the DB and stores the result with ex=PLAN_CACHE_TTL_SECONDS; a second call
   for the same user is served from the cache (zero extra DB calls); once the key is gone (Redis's
   own TTL eviction -- simulated here by deleting it directly, since nothing here renews it early),
   the next call misses again and re-fetches the DB.
2. Two different users are cached independently -- user A's cached plan is never read for user B,
   and vice versa.
3. Redis raising on GET falls back to the DB and still returns the correct plan -- never raises,
   never blocks past the fallback.
4. Redis raising on SET (the write-back after a DB fetch) doesn't raise either -- the plan is
   still returned correctly, just not cached, so the next call fetches the DB again too.
5. Redis unset entirely (REDIS_URL unset, the default in every test and in local dev) behaves
   exactly like before this change: every call fetches the DB, nothing cached, nothing raised.
6. Every known code path that writes `user_plan.plan` in this codebase invalidates the cache
   immediately after its write succeeds:
   a. POST /admin/set-user-plan (the only plan-change endpoint -- see its own comment: no
      payment webhook, trial system or expiry/downgrade job exists in this codebase yet, so this
      is genuinely the one real write path admin_set_user_plan covers).
   b. POST /account/delete (deletes the user_plan row itself, via ACCOUNT_DELETE_TABLES).
7. Daily budget enforcement still reads usage_log fresh on every call, even once the plan itself
   is being served from cache -- a plan-cache hit must never let usage/limit data go stale.
8. /session/heartbeat reuses the same get_user_plan() cache /chat (or anything else) already
   populated for that user -- no second DB round trip for the same user within the TTL.

Not tested: "an already-expired plan is never cached" / "ttl is clamped to the plan's own end
date." user_plan (see server.py's SELECT in get_user_plan and the upsert body in
admin_set_user_plan) has no expiry/end-date column at all in this codebase -- plan is set by hand
and stays set until the next explicit write, so there is nothing to clamp the TTL against today.
Confirmed via `grep -i expir server.py tables.sql` and the schema reconstruction notes in
supabase/staging_schema.sql, both turning up no such column. Test 1 above already confirms the
TTL stored is exactly PLAN_CACHE_TTL_SECONDS, never more, which is the whole contract that applies
here; see invalidate_plan_cache's own docstring for where a real expiry field would plug in later.

Run with: python test_plan_cache.py
"""
import asyncio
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
TOKENS = {"token-a": UID_A, "token-b": UID_B}
AUTH_A = {"Authorization": "Bearer token-a"}
ADMIN_KEY = "test-admin-plan-cache-key"


# ---------------- Fake Redis: just the three ops this cache uses ----------------

class FakeRedis:
    def __init__(self):
        self.store = {}  # key -> value
        self.get_calls = 0
        self.set_calls = 0
        self.delete_calls = 0
        self.last_ex = None
        self.raise_on_get = False
        self.raise_on_set = False
        self.raise_on_delete = False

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
        if self.raise_on_delete:
            raise ConnectionError("fake redis down")
        existed = key in self.store
        self.store.pop(key, None)
        return 1 if existed else 0


# ---------------- Fake Supabase: duck-typed, assigned directly to server.async_client ----------------
# Same boundary as test_chat_plan_lookup_dedup.py's FakeClient -- server.py's own helpers call
# .get/.post/.patch/.delete/.request directly on whatever server.async_client is, so a plain
# duck-typed fake works through a real TestClient call exactly as it does through a direct
# function call; no real httpx transport is needed anywhere in this file.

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
    """user_plan_rows: user_id -> plan string (absent = no row = "free" per get_user_plan's own
    fallback). usage_log_rows: rows returned for every usage_log GET (shared across all users --
    good enough for the single-user budget test below)."""
    def __init__(self, user_plan_rows=None, usage_log_rows=None):
        self.user_plan_rows = dict(user_plan_rows or {})
        self.usage_log_rows = list(usage_log_rows or [])
        self.user_plan_get_calls = 0
        self.user_plan_writes = []
        self.usage_log_calls = 0
        self.deleted_tables = []

    async def get(self, url, headers=None, params=None, **kw):
        url_s = str(url)
        if url_s.endswith("/auth/v1/user"):
            authz = (headers or {}).get("Authorization", "")
            uid = TOKENS.get(authz[7:]) if authz.lower().startswith("bearer ") else None
            return FakeResp(200, {"id": uid, "email": "x@example.com"}) if uid else FakeResp(401, {})
        table = _table(url_s)
        if table == "user_plan":
            self.user_plan_get_calls += 1
            uid = (params or {}).get("user_id", "").split("eq.")[-1]
            plan = self.user_plan_rows.get(uid)
            return FakeResp(200, [{"plan": plan, "first_paid_at": None}] if plan else [])
        if table == "usage_log":
            self.usage_log_calls += 1
            return FakeResp(200, list(self.usage_log_rows))
        if table in ("referrals", "chats"):
            return FakeResp(200, [])
        return FakeResp(200, [])

    async def post(self, url, headers=None, json=None, params=None, **kw):
        url_s = str(url)
        table = _table(url_s)
        if table == "user_plan":
            self.user_plan_writes.append(dict(json))
            self.user_plan_rows[json["user_id"]] = json["plan"]
            return FakeResp(200, [json])
        if "/storage/v1/object/list/" in url_s:
            return FakeResp(200, [])
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        return FakeResp(200, [], headers={"content-range": "*/0"})

    async def delete(self, url, headers=None, params=None, **kw):
        table = _table(str(url))
        self.deleted_tables.append(table)
        if table == "user_plan":
            uid = (params or {}).get("user_id", "").split("eq.")[-1]
            self.user_plan_rows.pop(uid, None)
        return FakeResp(200, [], headers={"content-range": "*/1"})

    async def request(self, method, url, headers=None, json=None, **kw):
        return FakeResp(200, [])


# ---------------- Shared setup/teardown ----------------

def reset_state():
    server.redis_client = None
    server._redis_consecutive_failures = 0
    server._redis_breaker_open_until = 0.0
    server._plan_cache_hits = 0
    server._plan_cache_misses = 0
    server._plan_cache_invalidations = 0
    server._todo_plan_cache.clear()
    server.ADMIN_PASSWORD = ADMIN_KEY


def make(user_plan_rows=None, usage_log_rows=None, with_redis=True):
    reset_state()
    fs = FakeSupabase(user_plan_rows=user_plan_rows, usage_log_rows=usage_log_rows)
    server.async_client = fs
    fr = None
    if with_redis:
        fr = FakeRedis()
        server.redis_client = fr
    return fs, fr


@pytest.fixture
def cache_env():
    before = len(_failed)
    fs, fr = make(user_plan_rows={UID_A: "pro", UID_B: "max"})
    yield fs, fr
    reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 1. hit then miss after (simulated) TTL expiry ----------------

def test_hit_then_miss_after_ttl(cache_env):
    print("\n# [1] cache miss fetches + stores with the configured TTL; a repeat call hits; after")
    print("# the key is gone (TTL eviction), the next call misses and re-fetches")
    fs, fr = cache_env
    key = server._PLAN_CACHE_KEY_PREFIX + UID_A

    plan1 = asyncio.run(server.get_user_plan(UID_A))
    check("first call returns the real plan", plan1 == "pro", plan1)
    check("exactly one DB call (miss)", fs.user_plan_get_calls == 1, fs.user_plan_get_calls)
    check("cache now holds the plan", fr.store.get(key) == "pro", fr.store)
    check("stored with exactly PLAN_CACHE_TTL_SECONDS, never more", fr.last_ex == server.PLAN_CACHE_TTL_SECONDS, fr.last_ex)
    check("miss counter is 1", server._plan_cache_misses == 1, server._plan_cache_misses)

    plan2 = asyncio.run(server.get_user_plan(UID_A))
    check("second call still correct", plan2 == "pro", plan2)
    check("still exactly one DB call (served from cache)", fs.user_plan_get_calls == 1, fs.user_plan_get_calls)
    check("hit counter is 1", server._plan_cache_hits == 1, server._plan_cache_hits)

    del fr.store[key]  # simulate Redis's own TTL eviction -- nothing here renews it early
    plan3 = asyncio.run(server.get_user_plan(UID_A))
    check("after eviction, a second DB call is made", fs.user_plan_get_calls == 2, fs.user_plan_get_calls)
    check("still returns the correct plan", plan3 == "pro", plan3)
    check("miss counter is now 2", server._plan_cache_misses == 2, server._plan_cache_misses)


# ---------------- 2. per-user isolation ----------------

def test_users_cached_independently(cache_env):
    print("\n# [2] user A's cached plan is never read for user B, and vice versa")
    fs, fr = cache_env
    plan_a = asyncio.run(server.get_user_plan(UID_A))
    plan_b = asyncio.run(server.get_user_plan(UID_B))
    check("A gets A's own plan", plan_a == "pro", plan_a)
    check("B gets B's own plan, not A's", plan_b == "max", plan_b)
    check("two separate DB calls (no cross-user cache hit)", fs.user_plan_get_calls == 2, fs.user_plan_get_calls)
    check("two separate cache keys", {server._PLAN_CACHE_KEY_PREFIX + UID_A, server._PLAN_CACHE_KEY_PREFIX + UID_B} <= set(fr.store), fr.store)

    # Repeat calls for each now hit their OWN cached entry, never the other user's.
    asyncio.run(server.get_user_plan(UID_A))
    asyncio.run(server.get_user_plan(UID_B))
    check("no new DB calls -- both served from their own cache entry", fs.user_plan_get_calls == 2, fs.user_plan_get_calls)


# ---------------- 3/4. fail open on Redis errors ----------------

def test_redis_down_on_get_falls_back_to_db(cache_env):
    print("\n# [3] Redis raising on GET falls back to the DB -- never raises, still correct")
    fs, fr = cache_env
    fr.raise_on_get = True
    plan = asyncio.run(server.get_user_plan(UID_A))
    check("still returns the correct plan", plan == "pro", plan)
    check("fell through to the DB", fs.user_plan_get_calls == 1, fs.user_plan_get_calls)
    plan2 = asyncio.run(server.get_user_plan(UID_A))
    check("still correct on a second call", plan2 == "pro", plan2)
    check("every call hits the DB while Redis GET keeps failing (nothing cached)", fs.user_plan_get_calls == 2, fs.user_plan_get_calls)


def test_redis_down_on_set_does_not_raise(cache_env):
    print("\n# [4] Redis raising on SET (the write-back) doesn't raise -- plan still correct, just not cached")
    fs, fr = cache_env
    fr.raise_on_set = True
    plan = asyncio.run(server.get_user_plan(UID_A))
    check("still returns the correct plan", plan == "pro", plan)
    check("DB was queried", fs.user_plan_get_calls == 1, fs.user_plan_get_calls)
    check("nothing got cached (the SET failed)", server._PLAN_CACHE_KEY_PREFIX + UID_A not in fr.store, fr.store)
    plan2 = asyncio.run(server.get_user_plan(UID_A))
    check("next call re-fetches the DB (nothing to hit)", fs.user_plan_get_calls == 2, fs.user_plan_get_calls)


def test_redis_unconfigured_matches_old_behavior(cache_env):
    print("\n# [5] Redis unset entirely (REDIS_URL unset, the default) behaves exactly like before this change")
    fs, _ = cache_env
    server.redis_client = None  # same as REDIS_URL never having been set
    for i in range(3):
        plan = asyncio.run(server.get_user_plan(UID_A))
        check(f"call {i + 1}: still correct with no Redis configured", plan == "pro", plan)
    check("every call fetched the DB (no caching at all without Redis)", fs.user_plan_get_calls == 3, fs.user_plan_get_calls)


# ---------------- 6. every plan-change path invalidates the cache ----------------

def test_admin_set_user_plan_invalidates_cache():
    print("\n# [6a] POST /admin/set-user-plan invalidates the cache for that user immediately")
    before = len(_failed)
    fs, fr = make(user_plan_rows={UID_A: "free"})
    try:
        asyncio.run(server.get_user_plan(UID_A))  # populate the cache with the OLD plan
        key = server._PLAN_CACHE_KEY_PREFIX + UID_A
        check("cache primed with the old plan", fr.store.get(key) == "free", fr.store)

        tc = TestClient(server.app)
        r = tc.post("/admin/set-user-plan", json={"user_id": UID_A, "plan": "pro"}, headers={"X-Admin-Key": ADMIN_KEY})
        check("plan change succeeds", r.status_code == 200 and r.json().get("success"), r.text)
        check("cache entry is gone immediately after the write", key not in fr.store, fr.store)
        check("invalidation counter incremented", server._plan_cache_invalidations == 1, server._plan_cache_invalidations)

        plan = asyncio.run(server.get_user_plan(UID_A))
        check("the NEW plan is seen immediately, not the stale cached one", plan == "pro", plan)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_account_delete_invalidates_cache():
    print("\n# [6b] POST /account/delete invalidates the cache for the deleted user")
    before = len(_failed)
    fs, fr = make(user_plan_rows={UID_A: "pro"})
    try:
        asyncio.run(server.get_user_plan(UID_A))
        key = server._PLAN_CACHE_KEY_PREFIX + UID_A
        check("cache primed", fr.store.get(key) == "pro", fr.store)

        tc = TestClient(server.app)
        r = tc.post("/account/delete", json={"confirm": "DELETE"}, headers=AUTH_A)
        check("delete succeeds", r.status_code == 200 and r.json() == {"deleted": True}, r.text)
        check("user_plan row was part of the generic delete loop", "user_plan" in fs.deleted_tables, fs.deleted_tables)
        check("cache entry is gone after deletion", key not in fr.store, fr.store)
        check("invalidation counter incremented", server._plan_cache_invalidations == 1, server._plan_cache_invalidations)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 7. daily budget stays live even on a plan-cache hit ----------------

def test_daily_limit_uses_live_usage_after_plan_cache_hit(cache_env):
    print("\n# [7] usage_log is still read fresh every call, even once the plan itself is cached")
    fs, fr = cache_env
    fs.usage_log_rows = [{"usage_date": server._ist_today(), "tokens_used": 0}]

    asyncio.run(server.get_user_plan(UID_A))  # prime the plan cache
    calls_after_prime = fs.user_plan_get_calls
    check("plan cache primed with one DB call", calls_after_prime == 1, calls_after_prime)

    asyncio.run(server.enforce_daily_budget(UID_A, "1.2.3.4"))
    usage_calls_1 = fs.usage_log_calls
    check("usage_log was queried on this call", usage_calls_1 > 0, usage_calls_1)
    check("plan still served from cache (no new get_user_plan DB call)", fs.user_plan_get_calls == calls_after_prime, fs.user_plan_get_calls)

    asyncio.run(server.enforce_daily_budget(UID_A, "1.2.3.4"))
    check("usage_log queried again on the SECOND call (never cached/stale)", fs.usage_log_calls > usage_calls_1, fs.usage_log_calls)
    check("plan still from cache on the second call too", fs.user_plan_get_calls == calls_after_prime, fs.user_plan_get_calls)


# ---------------- 8. heartbeat reuses the same cached lookup ----------------

def test_heartbeat_reuses_cached_plan_lookup():
    print("\n# [8] /session/heartbeat reuses get_user_plan's cache -- no second DB round trip")
    before = len(_failed)
    # "free" -> DEVICE_LIMITS["free"] is None -> heartbeat returns right after its own
    # get_user_plan call, with no further Supabase calls -- the simplest plan to isolate this.
    fs, fr = make(user_plan_rows={UID_A: "free"})
    try:
        asyncio.run(server.get_user_plan(UID_A))  # simulates /chat's own plan lookup this request cycle
        check("primed with exactly one DB call", fs.user_plan_get_calls == 1, fs.user_plan_get_calls)

        tc = TestClient(server.app)
        r = tc.post("/session/heartbeat", json={"user_id": UID_A, "device_id": "dev-aaaaaaaaaaaa-11111"}, headers=AUTH_A)
        check("heartbeat call succeeds", r.status_code == 200 and r.json().get("status") == "ok", r.text)
        check("heartbeat's own get_user_plan call was served from cache -- zero new DB calls", fs.user_plan_get_calls == 1, fs.user_plan_get_calls)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")

    test_hit_then_miss_after_ttl(make(user_plan_rows={UID_A: "pro", UID_B: "max"}))
    test_users_cached_independently(make(user_plan_rows={UID_A: "pro", UID_B: "max"}))
    test_redis_down_on_get_falls_back_to_db(make(user_plan_rows={UID_A: "pro", UID_B: "max"}))
    test_redis_down_on_set_does_not_raise(make(user_plan_rows={UID_A: "pro", UID_B: "max"}))
    test_redis_unconfigured_matches_old_behavior(make(user_plan_rows={UID_A: "pro", UID_B: "max"}))
    test_admin_set_user_plan_invalidates_cache()
    test_account_delete_invalidates_cache()
    test_daily_limit_uses_live_usage_after_plan_cache_hit(make(user_plan_rows={UID_A: "pro", UID_B: "max"}))
    test_heartbeat_reuses_cached_plan_lookup()
    reset_state()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
