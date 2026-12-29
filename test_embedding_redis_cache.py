"""Redis-backed embedding cache for get_embedding() (server.py) -- see the comment above
get_embedding itself for the full rationale. Binary, not layered: when Redis is available this
bypasses the Supabase embedding_cache table entirely (never reads or writes it); when Redis is
unavailable (REDIS_URL unset, or the shared breaker is open), this behaves exactly as it always
has against the Supabase table. test_embedding_cache_key.py already covers the no-Redis path and
the normalize_for_cache_key hashing itself in detail -- this file covers the Redis path and the
boundary between the two.

Offline-mock shape like test_plan_cache.py/test_token_verify_cache.py: Redis is a small
in-process fake, async_client/openai_async_client are small duck-typed fakes.

Checks:
1. Redis available + hit: get_embedding returns the cached vector, makes ZERO Supabase
   embedding_cache reads and ZERO OpenAI embeddings.create calls.
2. Redis available + miss: computes via OpenAI (exactly once), writes the result to Redis (not
   to the Supabase table), keyed with ex=EMBEDDING_CACHE_TTL_SECONDS (7 days).
3. The Redis key is derived from the normalized text AND the embedding model name (not just the
   text) -- two different model names for the same text must produce two different keys.
4. Redis raising on GET falls back to computing fresh (never raises) and still tries to cache
   the result to Redis afterward (not to Supabase) -- the binary choice doesn't flip mid-request.
5. Redis raising on SET doesn't raise -- the embedding is still returned correctly, just not
   cached; Supabase's embedding_cache table is still never touched either way.
6. Redis unset entirely (REDIS_URL unset, the default in local dev/production-without-Redis):
   behaves exactly like before Redis existed -- every call goes through the Supabase table.
7. The breaker being open (recent consecutive Redis failures) also routes a request through the
   Supabase-table path instead of raising or hanging -- same fail-open contract as every other
   Redis-backed cache in this codebase.

Run with: python test_embedding_redis_cache.py
"""
import asyncio
import hashlib
import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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


# ---------------- Fake Redis ----------------

class FakeRedis:
    def __init__(self):
        self.store = {}
        self.get_calls = 0
        self.set_calls = 0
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


# ---------------- Fake Supabase + OpenAI ----------------

class FakeResp:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data if data is not None else []

    def json(self):
        return self._data


class FakeSupabase:
    def __init__(self):
        self.embedding_cache_gets = 0
        self.embedding_cache_posts = []

    async def get(self, url, headers=None, **kw):
        if "embedding_cache" in str(url):
            self.embedding_cache_gets += 1
        return FakeResp(200, [])  # always a Supabase-side miss in this file

    async def post(self, url, headers=None, json=None, **kw):
        if "embedding_cache" in str(url):
            self.embedding_cache_posts.append(json)
        return FakeResp(201, [])


class FakeEmbeddings:
    def __init__(self, vector=None):
        self.calls = 0
        self.vector = vector if vector is not None else [0.1, 0.2, 0.3]

    async def create(self, model, input):
        self.calls += 1
        return types.SimpleNamespace(data=[types.SimpleNamespace(embedding=self.vector)])


class FakeOpenAI:
    def __init__(self, vector=None):
        self.embeddings = FakeEmbeddings(vector)


_REAL_ASYNC_CLIENT = server.async_client
_REAL_OPENAI_CLIENT = server.openai_async_client


def reset_state():
    server.redis_client = None
    server._redis_consecutive_failures = 0
    server._redis_breaker_open_until = 0.0
    # Restore the real clients every time -- leaving a FakeOpenAI/FakeSupabase in place would
    # break any LATER test in the same pytest session that triggers a real lifespan shutdown
    # (openai_async_client.close() has no such method on the fake).
    server.async_client = _REAL_ASYNC_CLIENT
    server.openai_async_client = _REAL_OPENAI_CLIENT


def make(with_redis=True):
    reset_state()
    fs = FakeSupabase()
    openai = FakeOpenAI()
    server.async_client = fs
    server.openai_async_client = openai
    fr = None
    if with_redis:
        fr = FakeRedis()
        server.redis_client = fr
    return fs, openai, fr


async def _settle():
    # get_embedding's own cache-write is fire-and-forget (asyncio.create_task) -- give it a couple
    # of ticks to actually run before a test inspects the result, same pattern as
    # test_embedding_cache_key.py's own test_embedding_input_untouched.
    await asyncio.sleep(0)
    await asyncio.sleep(0)


# ---------------- 1. Redis hit: zero table reads, zero OpenAI calls ----------------

def test_redis_hit_touches_nothing_else():
    print("\n# [1] a Redis hit returns the cached vector with zero Supabase reads and zero OpenAI calls")
    before = len(_failed)
    fs, openai, fr = make()
    try:
        key = server._embedding_redis_key("What is osmosis?")
        fr.store[key] = json.dumps([0.9, 0.8, 0.7])

        async def run():
            return await server.get_embedding("What is osmosis?")

        embedding = asyncio.run(run())
        check("the cached vector is returned", embedding == [0.9, 0.8, 0.7], embedding)
        check("zero Supabase embedding_cache reads", fs.embedding_cache_gets == 0, fs.embedding_cache_gets)
        check("zero Supabase embedding_cache writes", fs.embedding_cache_posts == [], fs.embedding_cache_posts)
        check("zero OpenAI embeddings.create calls", openai.embeddings.calls == 0, openai.embeddings.calls)
        check("exactly one Redis GET", fr.get_calls == 1, fr.get_calls)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 2. Redis miss: computes once, writes to Redis (not Supabase) ----------------

def test_redis_miss_computes_and_stores_in_redis():
    print("\n# [2] a Redis miss computes via OpenAI once and writes the result to Redis, not Supabase")
    before = len(_failed)
    fs, openai, fr = make()
    try:
        async def run():
            result = await server.get_embedding("What is osmosis?")
            await _settle()
            return result

        embedding = asyncio.run(run())
        check("the freshly computed vector is returned", embedding == [0.1, 0.2, 0.3], embedding)
        check("OpenAI was called exactly once", openai.embeddings.calls == 1, openai.embeddings.calls)
        check("Supabase embedding_cache was never read", fs.embedding_cache_gets == 0, fs.embedding_cache_gets)
        check("Supabase embedding_cache was never written either", fs.embedding_cache_posts == [], fs.embedding_cache_posts)
        key = server._embedding_redis_key("What is osmosis?")
        check("the result was written to Redis under the derived key", json.loads(fr.store.get(key, "null")) == [0.1, 0.2, 0.3], fr.store)
        check("stored with the 7-day TTL", fr.last_ex == server.EMBEDDING_CACHE_TTL_SECONDS, fr.last_ex)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 3. key folds in the model name ----------------

def test_redis_key_includes_model_name():
    print("\n# [3] the Redis key is derived from text + embedding model name -- not text alone")
    before = len(_failed)
    try:
        key1 = server._embedding_redis_key("What is osmosis?")
        saved_model = server.EMBEDDING_MODEL_NAME
        server.EMBEDDING_MODEL_NAME = "a-different-model"
        key2 = server._embedding_redis_key("What is osmosis?")
        server.EMBEDDING_MODEL_NAME = saved_model
        check("same text, different model name -> different Redis keys", key1 != key2, (key1, key2))
        expected = server._EMBEDDING_CACHE_KEY_PREFIX + hashlib.sha256(
            (server.normalize_for_cache_key("What is osmosis?") + "|" + server.EMBEDDING_MODEL_NAME).encode()
        ).hexdigest()
        check("key matches the documented sha256(normalized_text + '|' + model) formula", key1 == expected, (key1, expected))
    finally:
        pass
    assert_no_new_check_failures(_failed, before)


# ---------------- 4/5. fail open on Redis errors, without touching Supabase ----------------

def test_redis_down_on_get_computes_fresh_without_touching_supabase():
    print("\n# [4] Redis raising on GET falls back to computing fresh -- never raises, Supabase table still untouched")
    before = len(_failed)
    fs, openai, fr = make()
    try:
        fr.raise_on_get = True

        async def run():
            result = await server.get_embedding("What is osmosis?")
            await _settle()
            return result

        embedding = asyncio.run(run())
        check("still returns a correct, freshly computed vector", embedding == [0.1, 0.2, 0.3], embedding)
        check("OpenAI was called (the only way to get a fresh vector)", openai.embeddings.calls == 1, openai.embeddings.calls)
        check("the Supabase table path was never used despite the Redis GET failure",
              fs.embedding_cache_gets == 0 and fs.embedding_cache_posts == [], (fs.embedding_cache_gets, fs.embedding_cache_posts))
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_redis_down_on_set_does_not_raise():
    print("\n# [5] Redis raising on SET (the write-back) doesn't raise -- embedding still correct, just not cached")
    before = len(_failed)
    fs, openai, fr = make()
    try:
        fr.raise_on_set = True

        async def run():
            result = await server.get_embedding("What is osmosis?")
            await _settle()
            return result

        embedding = asyncio.run(run())
        check("still returns the correct vector", embedding == [0.1, 0.2, 0.3], embedding)
        check("nothing got cached in Redis (the SET failed)", fr.store == {}, fr.store)
        check("Supabase embedding_cache was still never touched", fs.embedding_cache_gets == 0 and fs.embedding_cache_posts == [])
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 6. Redis unset entirely: unchanged Supabase-table behavior ----------------

def test_redis_unconfigured_uses_supabase_table_exactly_as_before():
    print("\n# [6] Redis unset entirely -- every call goes through the Supabase embedding_cache table")
    before = len(_failed)
    fs, openai, fr = make(with_redis=False)
    try:
        async def run():
            result = await server.get_embedding("What is osmosis?")
            await _settle()
            return result

        embedding = asyncio.run(run())
        check("correct vector returned", embedding == [0.1, 0.2, 0.3], embedding)
        check("Supabase embedding_cache WAS read (the no-Redis path)", fs.embedding_cache_gets == 1, fs.embedding_cache_gets)
        check("Supabase embedding_cache WAS written to (the no-Redis path)", len(fs.embedding_cache_posts) == 1, fs.embedding_cache_posts)
        check("the Supabase write still uses the OLD (model-less) question_hash formula",
              fs.embedding_cache_posts[0]["question_hash"] == hashlib.sha256(server.normalize_for_cache_key("What is osmosis?").encode()).hexdigest(),
              fs.embedding_cache_posts[0])
        check("OpenAI called exactly once", openai.embeddings.calls == 1, openai.embeddings.calls)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 7. an open breaker also falls back to the Supabase-table path ----------------

def test_breaker_open_falls_back_to_supabase_table():
    print("\n# [7] the shared Redis breaker being open also routes through the Supabase-table path")
    before = len(_failed)
    fs, openai, fr = make()
    try:
        server._redis_breaker_open_until = server.time.monotonic() + 30  # simulate an open breaker

        async def run():
            result = await server.get_embedding("What is osmosis?")
            await _settle()
            return result

        embedding = asyncio.run(run())
        check("correct vector returned", embedding == [0.1, 0.2, 0.3], embedding)
        check("Redis was never touched while the breaker is open", fr.get_calls == 0 and fr.set_calls == 0, (fr.get_calls, fr.set_calls))
        check("fell through to the Supabase table instead", fs.embedding_cache_gets == 1 and len(fs.embedding_cache_posts) == 1)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for fn in (
        test_redis_hit_touches_nothing_else,
        test_redis_miss_computes_and_stores_in_redis,
        test_redis_key_includes_model_name,
        test_redis_down_on_get_computes_fresh_without_touching_supabase,
        test_redis_down_on_set_does_not_raise,
        test_redis_unconfigured_uses_supabase_table_exactly_as_before,
        test_breaker_open_falls_back_to_supabase_table,
    ):
        fn()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
