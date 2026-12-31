"""Diagram-exists cache for _diagram_exists_for -- Redis-backed by the SHA-256 of the normalized
question text plus a "diagrams version" counter, see server.py's own comment block above
_diagrams_version/_diagram_exists_for. Same offline-mock shape as test_plan_cache.py/
test_context_cache.py: a small in-process FakeRedis stands in for redis.asyncio.Redis, and a small
duck-typed FakeSupabase stands in for server.async_client; nothing here reaches a real Supabase
project, a real Redis, or a real OpenAI embedding call.

Checks:
1. A cache miss calls get_embedding + match_diagrams and stores the answer with
   ex=DIAGRAM_CACHE_TTL_SECONDS; a repeat call for the same (normalized) text is served from the
   cache (zero extra match_diagrams calls); after the key is gone (simulated TTL eviction), the
   next call misses and re-checks.
2. Different question text gets its own cache entry -- a hit on one text is never served for a
   different one.
3. Normalization matches get_embedding's own cache-key normalization (whitespace/trailing
   punctuation) -- "osmosis?" and "osmosis" share one cache entry, same text with different
   casing/whitespace does not create a second real lookup.
4. bump_diagrams_version makes every previously-cached answer miss on its very next lookup,
   without deleting any individual key.
5. Only a real (status-200) answer is ever cached -- a failed/thrown lookup still returns False
   exactly as before, but is never written to the cache as a confirmed "no diagram", so the next
   call for the same text still does a real check.
6. Redis raising on GET falls back to a real check and still returns the correct answer; Redis
   raising on SET doesn't raise either, and the answer still isn't cached.
7. Redis unset entirely behaves exactly like before this change.
8. Every admin write that changes the diagram library bumps the version: /admin/diagrams-create,
   /admin/diagram-update/{id}, /admin/diagram-delete/{id}, /admin/diagrams-backfill-embeddings.

Run with: python test_diagram_cache.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
import server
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


ADMIN_KEY = "test-admin-diagram-cache-key"


# ---------------- Fake Redis ----------------

class FakeRedis:
    def __init__(self):
        self.store = {}
        self.last_ex = None
        self.raise_on_get = False
        self.raise_on_set = False
        self.incr_calls = 0

    async def get(self, key):
        if self.raise_on_get:
            raise ConnectionError("fake redis down")
        return self.store.get(key)

    async def set(self, key, value, ex=None, **kw):
        self.last_ex = ex
        if self.raise_on_set:
            raise ConnectionError("fake redis down")
        self.store[key] = value
        return True

    async def incr(self, key):
        self.incr_calls += 1
        current = int(self.store.get(key, "0"))
        current += 1
        self.store[key] = str(current)
        return current


# ---------------- Fake Supabase / fake embedding ----------------

class FakeResp:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data if data is not None else []
        self.text = "" if status_code < 400 else "boom"
        self.headers = {}

    def json(self):
        return self._data


def _table(url):
    return str(url).split("/rest/v1/")[-1].split("?")[0]


class FakeSupabase:
    """has_diagram: whether match_diagrams' RPC should report a match. raise_on_match/
    fail_status_on_match: simulate a thrown/non-200 match_diagrams call. diagrams_rows:
    id -> row, backing the admin diagram-library endpoints used by the version-bump tests."""
    def __init__(self, has_diagram=True):
        self.has_diagram = has_diagram
        self.raise_on_match = False
        self.fail_status_on_match = None
        self.match_calls = 0
        self.diagrams_rows = {}
        self.next_id = 1

    async def get(self, url, headers=None, params=None, **kw):
        table = _table(str(url))
        if table == "diagrams":
            params = params or {}
            if "id" in params:
                rid = params["id"].split("eq.")[-1]
                row = self.diagrams_rows.get(int(rid))
                return FakeResp(200, [row] if row else [])
            rows = list(self.diagrams_rows.values())
            if params.get("embedding") == "is.null":
                rows = [r for r in rows if r.get("embedding") is None]
            return FakeResp(200, rows)
        return FakeResp(200, [])

    async def post(self, url, headers=None, json=None, params=None, **kw):
        url_s = str(url)
        if url_s.endswith("/rpc/match_diagrams"):
            self.match_calls += 1
            if self.raise_on_match:
                raise ConnectionError("fake db down")
            if self.fail_status_on_match:
                return FakeResp(self.fail_status_on_match, {"message": "boom"})
            return FakeResp(200, [{"id": 1}] if self.has_diagram else [])
        if _table(url_s) == "diagrams":
            row = dict(json)
            row["id"] = self.next_id
            self.next_id += 1
            self.diagrams_rows[row["id"]] = row
            return FakeResp(200, [row])
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        if _table(str(url)) == "diagrams":
            rid = int((params or {}).get("id", "eq.0").split("eq.")[-1])
            row = self.diagrams_rows.get(rid)
            if not row:
                return FakeResp(200, [])
            row.update(json)
            return FakeResp(200, [row])
        return FakeResp(200, [])

    async def delete(self, url, headers=None, params=None, **kw):
        if _table(str(url)) == "diagrams":
            rid = int((params or {}).get("id", "eq.0").split("eq.")[-1])
            row = self.diagrams_rows.pop(rid, None)
            return FakeResp(200, [row] if row else [])
        return FakeResp(200, [])

    async def request(self, method, url, headers=None, json=None, **kw):
        return FakeResp(200, [])


async def _fake_get_embedding(text):
    return [0.1, 0.2, 0.3]


_REAL_GET_EMBEDDING = server.get_embedding  # restored by reset_state() -- see its own comment


# ---------------- Shared setup/teardown ----------------

def reset_state():
    server.redis_client = None
    server._redis_consecutive_failures = 0
    server._redis_breaker_open_until = 0.0
    server._diagram_cache_hits = 0
    server._diagram_cache_misses = 0
    server._diagram_cache_invalidations = 0
    server.ADMIN_PASSWORD = ADMIN_KEY
    # make() below replaces this with _fake_get_embedding for every test in this file -- restore
    # the real one so later test files in the same pytest process never see the fake.
    server.get_embedding = _REAL_GET_EMBEDDING


def make(has_diagram=True, with_redis=True):
    reset_state()
    fs = FakeSupabase(has_diagram=has_diagram)
    server.async_client = fs
    server.get_embedding = _fake_get_embedding
    fr = None
    if with_redis:
        fr = FakeRedis()
        server.redis_client = fr
    return fs, fr


def _diag_key(text, version="0"):
    import hashlib
    return server._DIAGRAM_CACHE_KEY_PREFIX + version + ":" + hashlib.sha256(server.normalize_for_cache_key(text).encode()).hexdigest()


@pytest.fixture
def cache_env():
    before = len(_failed)
    fs, fr = make(has_diagram=True)
    yield fs, fr
    reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 1. hit then miss after (simulated) TTL expiry ----------------

def test_hit_then_miss_after_ttl(cache_env):
    print("\n# [1] a cache miss does a real check and stores it with the configured TTL; a repeat")
    print("# call for the same text hits; after the key is gone (TTL eviction) it re-checks")
    fs, fr = cache_env
    text = "Explain how osmosis differs from diffusion."
    key = _diag_key(text)

    exists1 = asyncio.run(server._diagram_exists_for(text))
    check("first call returns the real answer", exists1 is True, exists1)
    check("exactly one match_diagrams call (miss)", fs.match_calls == 1, fs.match_calls)
    check("cache now holds the answer", fr.store.get(key) == "1", fr.store)
    check("stored with exactly DIAGRAM_CACHE_TTL_SECONDS, never more", fr.last_ex == server.DIAGRAM_CACHE_TTL_SECONDS, fr.last_ex)
    check("miss counter is 1", server._diagram_cache_misses == 1, server._diagram_cache_misses)

    exists2 = asyncio.run(server._diagram_exists_for(text))
    check("second call still correct", exists2 is True, exists2)
    check("still exactly one match_diagrams call (served from cache)", fs.match_calls == 1, fs.match_calls)
    check("hit counter is 1", server._diagram_cache_hits == 1, server._diagram_cache_hits)

    del fr.store[key]
    exists3 = asyncio.run(server._diagram_exists_for(text))
    check("after eviction, a second real check is made", fs.match_calls == 2, fs.match_calls)
    check("still returns the correct answer", exists3 is True, exists3)


def test_false_answer_is_cached_too(cache_env):
    print("\n# [1b] a real False answer (no diagram) is cached just like a True one")
    fs, fr = make(has_diagram=False)
    text = "What's the capital of Australia?"
    key = _diag_key(text)
    exists1 = asyncio.run(server._diagram_exists_for(text))
    check("real answer is False", exists1 is False, exists1)
    check("cached as 0", fr.store.get(key) == "0", fr.store)
    exists2 = asyncio.run(server._diagram_exists_for(text))
    check("second call hits the cache and is still False", exists2 is False and fs.match_calls == 1, (exists2, fs.match_calls))


# ---------------- 2. different text gets its own entry ----------------

def test_different_text_different_entry(cache_env):
    print("\n# [2] a hit on one question's cache entry is never served for a different question")
    fs, fr = cache_env
    asyncio.run(server._diagram_exists_for("Explain how osmosis differs from diffusion."))
    asyncio.run(server._diagram_exists_for("State Mendel's law of segregation, with an example."))
    check("two real checks (no cross-text cache hit)", fs.match_calls == 2, fs.match_calls)
    check("two distinct cache keys", len(fr.store) >= 2, fr.store)


# ---------------- 3. normalization matches get_embedding's own ----------------

def test_normalization_shares_one_entry(cache_env):
    print("\n# [3] trailing punctuation/whitespace differences share one cache entry, same as")
    print("# get_embedding's own normalize_for_cache_key")
    fs, fr = cache_env
    asyncio.run(server._diagram_exists_for("Explain how osmosis differs from diffusion."))
    asyncio.run(server._diagram_exists_for("Explain how osmosis differs from diffusion"))  # no trailing period
    asyncio.run(server._diagram_exists_for("  Explain how osmosis differs from diffusion.  "))  # extra whitespace
    check("all three share one real check (one cache entry)", fs.match_calls == 1, fs.match_calls)


# ---------------- 4. version bump invalidates every cached answer ----------------

def test_bump_version_invalidates_without_deleting_keys(cache_env):
    print("\n# [4] bump_diagrams_version makes every previously-cached answer miss on its very")
    print("# next lookup, without deleting any individual key")
    fs, fr = cache_env
    text = "Explain how osmosis differs from diffusion."
    old_key = _diag_key(text, version="0")
    asyncio.run(server._diagram_exists_for(text))
    check("cached under version 0", old_key in fr.store, fr.store)

    asyncio.run(server.bump_diagrams_version())
    check("invalidation counter incremented", server._diagram_cache_invalidations == 1, server._diagram_cache_invalidations)
    check("the old version-0 key is still physically present (no per-key delete)", old_key in fr.store, fr.store)

    exists = asyncio.run(server._diagram_exists_for(text))
    check("next lookup after the bump is a real miss, not served from the stale version-0 entry",
          fs.match_calls == 2 and exists is True, (fs.match_calls, exists))
    new_key = _diag_key(text, version="1")
    check("re-cached under the new version", new_key in fr.store, fr.store)


# ---------------- 5. only a real success is ever cached ----------------

def test_exception_never_cached(cache_env):
    print("\n# [5a] a thrown match_diagrams call returns False (as today) but is never cached")
    fs, fr = cache_env
    fs.raise_on_match = True
    text = "Explain how osmosis differs from diffusion."
    key = _diag_key(text)
    exists1 = asyncio.run(server._diagram_exists_for(text))
    check("returns False on the exception", exists1 is False, exists1)
    check("nothing cached", key not in fr.store, fr.store)

    fs.raise_on_match = False
    exists2 = asyncio.run(server._diagram_exists_for(text))
    check("next call does a real check and gets the real answer", exists2 is True and fs.match_calls == 2, (exists2, fs.match_calls))
    check("that real answer IS now cached", fr.store.get(key) == "1", fr.store)


def test_non_200_never_cached(cache_env):
    print("\n# [5b] a non-200 match_diagrams response returns False but is never cached either")
    fs, fr = cache_env
    fs.fail_status_on_match = 500
    text = "Explain how osmosis differs from diffusion."
    key = _diag_key(text)
    exists1 = asyncio.run(server._diagram_exists_for(text))
    check("returns False on the failed status", exists1 is False, exists1)
    check("nothing cached", key not in fr.store, fr.store)


# ---------------- 6. fail open on Redis errors ----------------

def test_redis_down_on_get_falls_back_to_real_check(cache_env):
    print("\n# [6a] Redis raising on GET falls back to a real check -- never raises, still correct")
    fs, fr = cache_env
    fr.raise_on_get = True
    exists = asyncio.run(server._diagram_exists_for("Explain how osmosis differs from diffusion."))
    check("still returns the correct answer", exists is True, exists)
    exists2 = asyncio.run(server._diagram_exists_for("Explain how osmosis differs from diffusion."))
    check("still correct on a second call", exists2 is True, exists2)
    check("every call does a real check while Redis GET keeps failing", fs.match_calls == 2, fs.match_calls)


def test_redis_down_on_set_does_not_raise(cache_env):
    print("\n# [6b] Redis raising on SET doesn't raise -- answer still correct, just not cached")
    fs, fr = cache_env
    fr.raise_on_set = True
    text = "Explain how osmosis differs from diffusion."
    exists = asyncio.run(server._diagram_exists_for(text))
    check("still returns the correct answer", exists is True, exists)
    check("nothing got cached (the SET failed)", _diag_key(text) not in fr.store, fr.store)
    exists2 = asyncio.run(server._diagram_exists_for(text))
    check("next call re-checks for real (nothing to hit)", fs.match_calls == 2, fs.match_calls)


# ---------------- 7. Redis unset behaves exactly like before ----------------

def test_redis_unconfigured_matches_old_behavior(cache_env):
    print("\n# [7] Redis unset entirely (the default) behaves exactly like before this change")
    fs, _ = cache_env
    server.redis_client = None
    text = "Explain how osmosis differs from diffusion."
    for i in range(3):
        exists = asyncio.run(server._diagram_exists_for(text))
        check(f"call {i + 1}: still correct with no Redis configured", exists is True, exists)
    check("every call did a real check (no caching at all without Redis)", fs.match_calls == 3, fs.match_calls)


# ---------------- 8. every admin diagram-library write bumps the version ----------------

def test_admin_diagrams_create_bumps_version():
    print("\n# [8a] POST /admin/diagrams-create bumps the diagrams version")
    before = len(_failed)
    from fastapi.testclient import TestClient
    fs, fr = make()
    try:
        tc = TestClient(server.app)
        r = tc.post("/admin/diagrams-create", json={
            "subject": "Biology", "class": 11, "chapter": "Genetics", "name": "Punnett square",
            "image_url": "https://example.test/x.png",
        }, headers={"X-Admin-Key": ADMIN_KEY})
        check("create succeeds", r.status_code == 200 and r.json().get("diagram"), r.text)
        check("version bumped", fr.store.get(server._DIAGRAMS_VERSION_KEY) == "1", fr.store)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_diagram_update_bumps_version():
    print("\n# [8b] PATCH /admin/diagram-update/{id} bumps the diagrams version")
    before = len(_failed)
    from fastapi.testclient import TestClient
    fs, fr = make()
    fs.diagrams_rows[1] = {"id": 1, "subject": "Biology", "class": 11, "chapter": "Genetics",
                            "name": "Punnett square", "description": None, "image_url": "https://example.test/x.png",
                            "importance_rating": None, "reviewed": False, "created_at": "2026-01-01T00:00:00Z"}
    try:
        tc = TestClient(server.app)
        r = tc.patch("/admin/diagram-update/1", json={"reviewed": True}, headers={"X-Admin-Key": ADMIN_KEY})
        check("update succeeds", r.status_code == 200 and r.json().get("updated"), r.text)
        check("version bumped", fr.store.get(server._DIAGRAMS_VERSION_KEY) == "1", fr.store)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_diagram_delete_bumps_version():
    print("\n# [8c] DELETE /admin/diagram-delete/{id} bumps the diagrams version")
    before = len(_failed)
    from fastapi.testclient import TestClient
    fs, fr = make()
    fs.diagrams_rows[1] = {"id": 1, "image_url": "https://example.test/x.png"}
    try:
        tc = TestClient(server.app)
        r = tc.delete("/admin/diagram-delete/1", headers={"X-Admin-Key": ADMIN_KEY})
        check("delete succeeds", r.status_code == 200 and r.json().get("success"), r.text)
        check("version bumped", fr.store.get(server._DIAGRAMS_VERSION_KEY) == "1", fr.store)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_diagrams_backfill_embeddings_bumps_version():
    print("\n# [8d] POST /admin/diagrams-backfill-embeddings bumps the diagrams version (only")
    print("# when it actually updates at least one row)")
    before = len(_failed)
    from fastapi.testclient import TestClient
    fs, fr = make()
    fs.diagrams_rows[1] = {"id": 1, "name": "Punnett square", "description": None, "chapter": "Genetics", "embedding": None}
    try:
        tc = TestClient(server.app)
        r = tc.post("/admin/diagrams-backfill-embeddings", headers={"X-Admin-Key": ADMIN_KEY})
        check("backfill succeeds", r.status_code == 200 and r.json().get("updated") == 1, r.text)
        check("version bumped", fr.store.get(server._DIAGRAMS_VERSION_KEY) == "1", fr.store)

        # A second run with nothing left to backfill must NOT bump the version again.
        r2 = tc.post("/admin/diagrams-backfill-embeddings", headers={"X-Admin-Key": ADMIN_KEY})
        check("second run finds nothing to update", r2.json().get("updated") == 0, r2.text)
        check("version NOT bumped again when there was nothing to update", fr.store.get(server._DIAGRAMS_VERSION_KEY) == "1", fr.store)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")

    test_hit_then_miss_after_ttl(make(has_diagram=True))
    test_false_answer_is_cached_too(make(has_diagram=True))
    test_different_text_different_entry(make(has_diagram=True))
    test_normalization_shares_one_entry(make(has_diagram=True))
    test_bump_version_invalidates_without_deleting_keys(make(has_diagram=True))
    test_exception_never_cached(make(has_diagram=True))
    test_non_200_never_cached(make(has_diagram=True))
    test_redis_down_on_get_falls_back_to_real_check(make(has_diagram=True))
    test_redis_down_on_set_does_not_raise(make(has_diagram=True))
    test_redis_unconfigured_matches_old_behavior(make(has_diagram=True))
    test_admin_diagrams_create_bumps_version()
    test_admin_diagram_update_bumps_version()
    test_admin_diagram_delete_bumps_version()
    test_admin_diagrams_backfill_embeddings_bumps_version()
    reset_state()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
