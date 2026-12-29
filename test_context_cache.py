"""Student-history cache for fetch_student_mistake_rows / fetch_mock_wrong_rows -- Redis-backed
per verified user id, see server.py's own comment block above those functions. Same offline-mock
shape as test_plan_cache.py: a small in-process FakeRedis stands in for redis.asyncio.Redis, and a
small duck-typed FakeSupabase stands in for server.async_client; nothing here reaches a real
Supabase project or a real Redis.

Checks:
1. A cache miss fetches the DB and stores the result with ex=CONTEXT_CACHE_TTL_SECONDS; a repeat
   call for the same user is served from the cache (zero extra DB calls); after the key is gone
   (simulated TTL eviction), the next call misses and re-fetches.
2. fetch_student_mistake_rows and fetch_mock_wrong_rows are cached under separate keys for the
   same user -- a hit on one is never served from the other's entry.
3. Two different users are cached independently.
4. Redis raising on GET falls back to the DB and still returns the correct rows.
5. Redis raising on SET doesn't raise -- rows are still returned correctly, just not cached.
6. A DB exception is never cached as an empty list: the next call still hits the DB, not a
   falsely-cached [].
7. Redis unset entirely behaves exactly like before this change.
8. Every known write path invalidates both cache entries for that user:
   a. POST /me/context-cache/invalidate -- the client-triggered hook for saved_questions
      insert/delete, which happens directly against Supabase with the anon key, never through
      this server.
   b. A successful mock-test grade (_grade_attempt), both the fresh-insert path and the
      concurrent-retry (409-already-written) path.
   c. POST /account/delete.

Run with: python test_context_cache.py
"""
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone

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
AUTH_B = {"Authorization": "Bearer token-b"}


# ---------------- Fake Redis: same shape as test_plan_cache.py's ----------------

class FakeRedis:
    def __init__(self):
        self.store = {}
        self.set_calls = 0
        self.last_ex = None
        self.raise_on_get = False
        self.raise_on_set = False

    async def get(self, key):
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

    async def delete(self, *keys):
        existed = sum(1 for k in keys if k in self.store)
        for k in keys:
            self.store.pop(k, None)
        return existed


# ---------------- Fake Supabase: duck-typed, assigned directly to server.async_client ----------------

class FakeResp:
    def __init__(self, status_code=200, data=None, headers=None):
        self.status_code = status_code
        self._data = data if data is not None else []
        self.text = "" if status_code < 400 else "boom"
        self.headers = headers or {}

    def json(self):
        return self._data


def _table(url):
    return str(url).split("/rest/v1/")[-1].split("?")[0]


class FakeSupabase:
    """saved_questions_rows / mock_wrong_source_rows: user_id -> list of rows, exactly the shape
    fetch_student_mistake_rows/fetch_mock_wrong_rows each read. pyq_rows: answer-key rows for
    _grade_attempt's own GET (only exercised by the write-path tests below)."""
    def __init__(self, saved_questions_rows=None, mock_wrong_source_rows=None, pyq_rows=None):
        self.saved_questions_rows = dict(saved_questions_rows or {})
        self.mock_wrong_source_rows = dict(mock_wrong_source_rows or {})
        self.pyq_rows = list(pyq_rows or [])
        self.saved_questions_get_calls = 0
        self.mock_results_get_calls = 0
        self.mock_results_writes = []
        self.deleted_tables = []
        self.raise_on_saved_questions = False
        self.raise_on_mock_results = False

    async def get(self, url, headers=None, params=None, **kw):
        url_s = str(url)
        if url_s.endswith("/auth/v1/user"):
            authz = (headers or {}).get("Authorization", "")
            uid = TOKENS.get(authz[7:]) if authz.lower().startswith("bearer ") else None
            return FakeResp(200, {"id": uid, "email": "x@example.com"}) if uid else FakeResp(401, {})
        table = _table(url_s)
        params = params or {}
        if table == "saved_questions":
            self.saved_questions_get_calls += 1
            if self.raise_on_saved_questions:
                raise ConnectionError("fake db down")
            uid = params.get("user_id", "").split("eq.")[-1]
            rows = self.saved_questions_rows.get(uid, [])
            return FakeResp(200, [{"subject": r["subject"], "chapter": r["chapter"]} for r in rows])
        if table == "mock_results":
            if "id" in params:  # _mock_result_get's by-id lookup (the 409-retry path)
                rid = params["id"].split("eq.")[-1]
                row = next((r for r in self.mock_results_writes if str(r.get("id")) == rid), None)
                return FakeResp(200, [row] if row else [])
            self.mock_results_get_calls += 1
            if self.raise_on_mock_results:
                raise ConnectionError("fake db down")
            uid = params.get("user_id", "").split("eq.")[-1]
            rows = self.mock_wrong_source_rows.get(uid, [])
            return FakeResp(200, [{"question_details": r["question_details"]} for r in rows])
        if table == "pyq":
            ids_arg = params.get("id", "")
            ids = ids_arg[len("in.("):-1].split(",") if ids_arg.startswith("in.(") else []
            return FakeResp(200, [r for r in self.pyq_rows if str(r["id"]) in ids])
        return FakeResp(200, [])

    async def post(self, url, headers=None, json=None, params=None, **kw):
        table = _table(str(url))
        if table == "mock_results":
            row = dict(json)
            self.mock_results_writes.append(row)
            return FakeResp(200, [row])
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        return FakeResp(200, [], headers={"content-range": "*/0"})

    async def delete(self, url, headers=None, params=None, **kw):
        table = _table(str(url))
        self.deleted_tables.append(table)
        return FakeResp(200, [], headers={"content-range": "*/1"})

    async def request(self, method, url, headers=None, json=None, **kw):
        return FakeResp(200, [])


# ---------------- Shared setup/teardown ----------------

def reset_state():
    server.redis_client = None
    server._redis_consecutive_failures = 0
    server._redis_breaker_open_until = 0.0
    server._context_cache_hits = 0
    server._context_cache_misses = 0
    server._context_cache_invalidations = 0
    server._rate_buckets.clear()
    server._rate_windows.clear()


def make(saved_questions_rows=None, mock_wrong_source_rows=None, pyq_rows=None, with_redis=True):
    reset_state()
    fs = FakeSupabase(saved_questions_rows=saved_questions_rows, mock_wrong_source_rows=mock_wrong_source_rows, pyq_rows=pyq_rows)
    server.async_client = fs
    fr = None
    if with_redis:
        fr = FakeRedis()
        server.redis_client = fr
    return fs, fr


SAVED_A = [{"subject": "Biology", "chapter": "Genetics"}, {"subject": "Physics", "chapter": "Optics"}]
WRONG_A = [{"question_details": [{"status": "wrong", "subject": "Chemistry", "chapter": "Bonding"}, {"status": "correct", "subject": "Physics", "chapter": "Optics"}]}]
SAVED_B = [{"subject": "Biology", "chapter": "Ecology"}]
WRONG_B = [{"question_details": [{"status": "wrong", "subject": "Biology", "chapter": "Ecology"}]}]


@pytest.fixture
def cache_env():
    before = len(_failed)
    fs, fr = make(
        saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B},
        mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B},
    )
    yield fs, fr
    reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 1. hit then miss after (simulated) TTL expiry ----------------

def test_mistake_rows_hit_then_miss_after_ttl(cache_env):
    print("\n# [1] fetch_student_mistake_rows: miss fetches+stores with the configured TTL, a repeat")
    print("# call hits, and after the key is gone (TTL eviction) the next call misses and re-fetches")
    fs, fr = cache_env
    key = server._MISTAKE_ROWS_CACHE_PREFIX + UID_A

    rows1 = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("first call returns the real rows", rows1 == SAVED_A, rows1)
    check("exactly one DB call (miss)", fs.saved_questions_get_calls == 1, fs.saved_questions_get_calls)
    check("cache now holds the rows", fr.store.get(key) is not None, fr.store)
    check("stored with exactly CONTEXT_CACHE_TTL_SECONDS, never more", fr.last_ex == server.CONTEXT_CACHE_TTL_SECONDS, fr.last_ex)
    check("miss counter is 1", server._context_cache_misses == 1, server._context_cache_misses)

    rows2 = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("second call still correct", rows2 == SAVED_A, rows2)
    check("still exactly one DB call (served from cache)", fs.saved_questions_get_calls == 1, fs.saved_questions_get_calls)
    check("hit counter is 1", server._context_cache_hits == 1, server._context_cache_hits)

    del fr.store[key]  # simulate Redis's own TTL eviction
    rows3 = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("after eviction, a second DB call is made", fs.saved_questions_get_calls == 2, fs.saved_questions_get_calls)
    check("still returns the correct rows", rows3 == SAVED_A, rows3)


def test_mock_wrong_rows_hit_then_miss_after_ttl(cache_env):
    print("\n# [1b] fetch_mock_wrong_rows: same hit/miss/TTL-eviction shape")
    fs, fr = cache_env
    key = server._MOCK_WRONG_ROWS_CACHE_PREFIX + UID_A
    expected = [{"subject": "Chemistry", "chapter": "Bonding"}]

    rows1 = asyncio.run(server.fetch_mock_wrong_rows(UID_A))
    check("first call returns only the wrong entries", rows1 == expected, rows1)
    check("exactly one DB call (miss)", fs.mock_results_get_calls == 1, fs.mock_results_get_calls)

    rows2 = asyncio.run(server.fetch_mock_wrong_rows(UID_A))
    check("second call hits the cache", rows2 == expected and fs.mock_results_get_calls == 1, (rows2, fs.mock_results_get_calls))

    del fr.store[key]
    rows3 = asyncio.run(server.fetch_mock_wrong_rows(UID_A))
    check("after eviction, re-fetches", fs.mock_results_get_calls == 2 and rows3 == expected, (fs.mock_results_get_calls, rows3))


# ---------------- 2. separate keys for the two functions, same user ----------------

def test_mistake_and_mock_wrong_use_separate_cache_entries(cache_env):
    print("\n# [2] a hit on fetch_student_mistake_rows' cache entry is never served from")
    print("# fetch_mock_wrong_rows' entry for the same user, and vice versa")
    fs, fr = cache_env
    asyncio.run(server.fetch_student_mistake_rows(UID_A))
    asyncio.run(server.fetch_mock_wrong_rows(UID_A))
    check("two distinct keys exist", {server._MISTAKE_ROWS_CACHE_PREFIX + UID_A, server._MOCK_WRONG_ROWS_CACHE_PREFIX + UID_A} <= set(fr.store), fr.store)
    check("mistake rows cached under its own key only", fr.store[server._MISTAKE_ROWS_CACHE_PREFIX + UID_A] != fr.store[server._MOCK_WRONG_ROWS_CACHE_PREFIX + UID_A], fr.store)


# ---------------- 3. per-user isolation ----------------

def test_users_cached_independently(cache_env):
    print("\n# [3] user A's cached rows are never read for user B, and vice versa")
    fs, fr = cache_env
    a = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    b = asyncio.run(server.fetch_student_mistake_rows(UID_B))
    check("A gets A's own rows", a == SAVED_A, a)
    check("B gets B's own rows, not A's", b == SAVED_B, b)
    check("two separate DB calls", fs.saved_questions_get_calls == 2, fs.saved_questions_get_calls)

    asyncio.run(server.fetch_student_mistake_rows(UID_A))
    asyncio.run(server.fetch_student_mistake_rows(UID_B))
    check("no new DB calls -- both served from their own cache entry", fs.saved_questions_get_calls == 2, fs.saved_questions_get_calls)


# ---------------- 4/5. fail open on Redis errors ----------------

def test_redis_down_on_get_falls_back_to_db(cache_env):
    print("\n# [4] Redis raising on GET falls back to the DB -- never raises, still correct")
    fs, fr = cache_env
    fr.raise_on_get = True
    rows = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("still returns the correct rows", rows == SAVED_A, rows)
    rows2 = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("still correct on a second call", rows2 == SAVED_A, rows2)
    check("every call hits the DB while Redis GET keeps failing", fs.saved_questions_get_calls == 2, fs.saved_questions_get_calls)


def test_redis_down_on_set_does_not_raise(cache_env):
    print("\n# [5] Redis raising on SET doesn't raise -- rows still correct, just not cached")
    fs, fr = cache_env
    fr.raise_on_set = True
    rows = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("still returns the correct rows", rows == SAVED_A, rows)
    check("nothing got cached (the SET failed)", server._MISTAKE_ROWS_CACHE_PREFIX + UID_A not in fr.store, fr.store)
    rows2 = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("next call re-fetches the DB (nothing to hit)", fs.saved_questions_get_calls == 2, fs.saved_questions_get_calls)


# ---------------- 6. a DB exception is never cached as an empty list ----------------

def test_db_exception_never_cached_as_empty(cache_env):
    print("\n# [6] a DB exception must never be cached as an empty list -- the next call still")
    print("# hits the DB for real, not a falsely-cached []")
    fs, fr = cache_env
    fs.raise_on_saved_questions = True
    rows = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("returns [] on the exception (same as today)", rows == [], rows)
    check("nothing cached", server._MISTAKE_ROWS_CACHE_PREFIX + UID_A not in fr.store, fr.store)

    fs.raise_on_saved_questions = False
    rows2 = asyncio.run(server.fetch_student_mistake_rows(UID_A))
    check("next call reaches the DB for real and gets the real rows", rows2 == SAVED_A, rows2)
    check("that real result IS now cached", fr.store.get(server._MISTAKE_ROWS_CACHE_PREFIX + UID_A) is not None, fr.store)


# ---------------- 7. Redis unset behaves exactly like before ----------------

def test_redis_unconfigured_matches_old_behavior(cache_env):
    print("\n# [7] Redis unset entirely (the default) behaves exactly like before this change")
    fs, _ = cache_env
    server.redis_client = None
    for i in range(3):
        rows = asyncio.run(server.fetch_student_mistake_rows(UID_A))
        check(f"call {i + 1}: still correct with no Redis configured", rows == SAVED_A, rows)
    check("every call fetched the DB", fs.saved_questions_get_calls == 3, fs.saved_questions_get_calls)


# ---------------- 8. every write path invalidates both entries ----------------

def test_invalidate_endpoint_wipes_both_entries():
    print("\n# [8a] POST /me/context-cache/invalidate wipes both cache entries for that user")
    before = len(_failed)
    fs, fr = make(saved_questions_rows={UID_A: SAVED_A}, mock_wrong_source_rows={UID_A: WRONG_A})
    try:
        asyncio.run(server.fetch_student_mistake_rows(UID_A))
        asyncio.run(server.fetch_mock_wrong_rows(UID_A))
        k1, k2 = server._MISTAKE_ROWS_CACHE_PREFIX + UID_A, server._MOCK_WRONG_ROWS_CACHE_PREFIX + UID_A
        check("both primed", k1 in fr.store and k2 in fr.store, fr.store)

        tc = TestClient(server.app)
        r = tc.post("/me/context-cache/invalidate", headers=AUTH_A)
        check("call succeeds", r.status_code == 200 and r.json().get("ok"), r.text)
        check("both entries gone", k1 not in fr.store and k2 not in fr.store, fr.store)
        check("invalidation counter incremented", server._context_cache_invalidations == 1, server._context_cache_invalidations)

        r2 = tc.post("/me/context-cache/invalidate", headers={"Authorization": "Bearer bogus"})
        check("an unauthenticated caller is rejected", r2.status_code == 401, r2.status_code)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def _make_attempt(user_id, question_ids, result_id=None):
    return {
        "id": str(uuid.uuid4()), "user_id": user_id, "kind": "random",
        "question_ids": question_ids, "result_id": result_id or str(uuid.uuid4()),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "mock_test_id": None, "mock_name": None,
    }


def test_grade_attempt_invalidates_cache():
    print("\n# [8b] a successful mock-test grade (_grade_attempt) invalidates both entries --")
    print("# both the fresh-insert path and the concurrent-retry (409-already-written) path")
    before = len(_failed)
    fs, fr = make(
        saved_questions_rows={UID_A: SAVED_A}, mock_wrong_source_rows={UID_A: WRONG_A},
        pyq_rows=[{"id": "q1", "subject": "Biology", "correct_answer": "a"}],
    )
    try:
        asyncio.run(server.fetch_student_mistake_rows(UID_A))
        asyncio.run(server.fetch_mock_wrong_rows(UID_A))
        k1, k2 = server._MISTAKE_ROWS_CACHE_PREFIX + UID_A, server._MOCK_WRONG_ROWS_CACHE_PREFIX + UID_A
        check("both primed before grading", k1 in fr.store and k2 in fr.store, fr.store)

        attempt = _make_attempt(UID_A, ["q1"])
        asyncio.run(server._grade_attempt(attempt, {"q1": "a"}, datetime.now(timezone.utc)))
        check("fresh-insert grade wipes both entries", k1 not in fr.store and k2 not in fr.store, fr.store)
        check("invalidation counter incremented", server._context_cache_invalidations == 1, server._context_cache_invalidations)

        # Re-prime, then simulate a concurrent retry that lands on the 409 (already-written) path.
        asyncio.run(server.fetch_student_mistake_rows(UID_A))
        asyncio.run(server.fetch_mock_wrong_rows(UID_A))
        check("re-primed", k1 in fr.store and k2 in fr.store, fr.store)
        retry_attempt = _make_attempt(UID_A, ["q1"], result_id=attempt["result_id"])

        async def _post_409(url, headers=None, json=None, params=None, **kw):
            return FakeResp(409, {"message": "duplicate"})
        fs.post = _post_409
        asyncio.run(server._grade_attempt(retry_attempt, {"q1": "a"}, datetime.now(timezone.utc)))
        check("409-retry path also wipes both entries", k1 not in fr.store and k2 not in fr.store, fr.store)
        check("invalidation counter incremented again", server._context_cache_invalidations == 2, server._context_cache_invalidations)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_account_delete_invalidates_cache():
    print("\n# [8c] POST /account/delete invalidates both cache entries for the deleted user")
    before = len(_failed)
    # conftest.py already sets SUPABASE_SERVICE_KEY/SUPABASE_KEY to two distinct dummy strings --
    # no override needed here (account_delete only refuses when they're equal or unset).
    fs, fr = make(saved_questions_rows={UID_A: SAVED_A}, mock_wrong_source_rows={UID_A: WRONG_A})
    try:
        asyncio.run(server.fetch_student_mistake_rows(UID_A))
        asyncio.run(server.fetch_mock_wrong_rows(UID_A))
        k1, k2 = server._MISTAKE_ROWS_CACHE_PREFIX + UID_A, server._MOCK_WRONG_ROWS_CACHE_PREFIX + UID_A
        check("both primed", k1 in fr.store and k2 in fr.store, fr.store)

        tc = TestClient(server.app)
        r = tc.post("/account/delete", json={"confirm": "DELETE"}, headers=AUTH_A)
        check("delete succeeds", r.status_code == 200 and r.json() == {"deleted": True}, r.text)
        check("both entries gone after deletion", k1 not in fr.store and k2 not in fr.store, fr.store)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")

    test_mistake_rows_hit_then_miss_after_ttl(make(saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B}, mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B}))
    test_mock_wrong_rows_hit_then_miss_after_ttl(make(saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B}, mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B}))
    test_mistake_and_mock_wrong_use_separate_cache_entries(make(saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B}, mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B}))
    test_users_cached_independently(make(saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B}, mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B}))
    test_redis_down_on_get_falls_back_to_db(make(saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B}, mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B}))
    test_redis_down_on_set_does_not_raise(make(saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B}, mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B}))
    test_db_exception_never_cached_as_empty(make(saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B}, mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B}))
    test_redis_unconfigured_matches_old_behavior(make(saved_questions_rows={UID_A: SAVED_A, UID_B: SAVED_B}, mock_wrong_source_rows={UID_A: WRONG_A, UID_B: WRONG_B}))
    test_invalidate_endpoint_wipes_both_entries()
    test_grade_attempt_invalidates_cache()
    test_account_delete_invalidates_cache()
    reset_state()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
