"""Staging-only fake-AI mode (server.py) for the loadtest/ load-test script, and the
LOADTEST_KEY per-IP rate-limit bypass that goes with it.

Both gates read APP_ENV and their own env var dynamically, like /health/ready's own `env` field
(see test_staging_env_markers.py) -- so, unlike the staging CORS middleware, they can be
exercised by monkeypatching the already-imported server module directly, no subprocess needed.

Run with: pytest test_fake_ai_mode.py
Fully offline: no real DeepSeek/Qwen/Gemini/OpenAI client is ever touched when a fake branch is
taken (asserted below by pointing those clients at `None`), and log_provider_usage/
log_token_usage(_with_bonus)/log_media_doubt are patched to recording fakes, following the same
Recorder pattern as test_cost_fixes.py.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import conftest  # noqa: F401 -- dummy provider-key env vars before server.py's module load
import pytest
import server
from fastapi import Depends
from fastapi.testclient import TestClient


async def _drain(gen):
    """Same helper as test_cost_fixes.py: collects every chunk, then awaits every fire-and-
    forget asyncio.create_task() the generator scheduled (usage/cost logging), so assertions
    below can see their effects."""
    out = "".join([c async for c in gen])
    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    return out


class Recorder:
    """Patches the logging helpers fake-AI mode calls into recording fakes, and points both real
    provider clients at `None` so touching either raises instead of silently working."""
    def __enter__(self):
        self._saved = (
            server.log_provider_usage, server.log_token_usage_with_bonus, server.log_token_usage,
            server.log_media_doubt, server.qwen_async_client, server.deepseek_async_client,
            server.openai_async_client,
        )
        self.provider, self.budget, self.media = [], [], []

        async def rec_provider(*a, **k):
            self.provider.append((a, k))

        async def rec_budget(user_id, tokens, ip=""):
            self.budget.append(tokens)

        async def rec_media(user_id, ip, doubt_type, files, text):
            self.media.append((doubt_type, text))

        server.log_provider_usage = rec_provider
        server.log_token_usage_with_bonus = rec_budget
        server.log_token_usage = rec_budget
        server.log_media_doubt = rec_media
        server.qwen_async_client = None
        server.deepseek_async_client = None
        server.openai_async_client = None
        return self

    def __exit__(self, *exc):
        (server.log_provider_usage, server.log_token_usage_with_bonus, server.log_token_usage,
         server.log_media_doubt, server.qwen_async_client, server.deepseek_async_client,
         server.openai_async_client) = self._saved


@pytest.fixture(autouse=True)
def _restore_env():
    saved_app_env = server.APP_ENV
    saved_vars = {k: os.environ.get(k) for k in (
        "FAKE_AI_MODE", "FAKE_EMBEDDINGS", "LOADTEST_KEY",
        "FAKE_AI_FIRST_TOKEN_MS", "FAKE_AI_TOKENS_PER_SEC", "FAKE_AI_OUTPUT_TOKENS",
    )}
    yield
    server.APP_ENV = saved_app_env
    for k, v in saved_vars.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


# ---------------------------------------------------------------- gating: _fake_ai_mode / _fake_embeddings_mode

@pytest.mark.parametrize("app_env,flag,expected", [
    ("production", "true", False),   # production: never, even with the flag on
    ("production", None, False),
    ("staging", None, False),        # staging without the flag: off
    ("staging", "false", False),
    ("staging", "true", True),       # both set: on
])
def test_fake_ai_mode_gating(app_env, flag, expected):
    server.APP_ENV = app_env
    if flag is None:
        os.environ.pop("FAKE_AI_MODE", None)
    else:
        os.environ["FAKE_AI_MODE"] = flag
    assert server._fake_ai_mode() is expected


@pytest.mark.parametrize("app_env,flag,expected", [
    ("production", "true", False),
    ("staging", None, False),
    ("staging", "true", True),
])
def test_fake_embeddings_mode_gating(app_env, flag, expected):
    server.APP_ENV = app_env
    if flag is None:
        os.environ.pop("FAKE_EMBEDDINGS", None)
    else:
        os.environ["FAKE_EMBEDDINGS"] = flag
    assert server._fake_embeddings_mode() is expected


# ---------------------------------------------------------------- /health/ready

def test_production_health_ready_has_no_fake_ai_field():
    server.APP_ENV = "production"
    os.environ["FAKE_AI_MODE"] = "true"  # even if someone sets this by mistake on prod
    saved_cache = dict(server._health_ready_cache)
    try:
        server._health_ready_cache["ok"] = True
        server._health_ready_cache["checked_at"] = __import__("time").monotonic()
        resp = TestClient(server.app).get("/health/ready")
        assert resp.json() == {"status": "ok", "env": "production"}
        assert "fake_ai" not in resp.json() and "fake_embeddings" not in resp.json()
    finally:
        server._health_ready_cache.clear()
        server._health_ready_cache.update(saved_cache)


def test_staging_health_ready_reports_fake_ai_state():
    server.APP_ENV = "staging"
    os.environ["FAKE_AI_MODE"] = "true"
    os.environ["FAKE_EMBEDDINGS"] = "false"
    saved_cache = dict(server._health_ready_cache)
    try:
        server._health_ready_cache["ok"] = True
        server._health_ready_cache["checked_at"] = __import__("time").monotonic()
        resp = TestClient(server.app).get("/health/ready")
        assert resp.json() == {"status": "ok", "env": "staging", "fake_ai": True, "fake_embeddings": False}
    finally:
        server._health_ready_cache.clear()
        server._health_ready_cache.update(saved_cache)


# ---------------------------------------------------------------- LOADTEST_KEY bypass

def test_loadtest_key_ignored_outside_staging():
    server.APP_ENV = "production"
    os.environ["LOADTEST_KEY"] = "secret123"
    assert server._loadtest_key() == ""
    scope = {"type": "http", "headers": [(b"x-loadtest-key", b"secret123")]}
    assert server._loadtest_bypass(server.Request(scope)) is False


def test_loadtest_bypass_requires_matching_header_on_staging():
    server.APP_ENV = "staging"
    os.environ["LOADTEST_KEY"] = "secret123"
    good = server.Request({"type": "http", "headers": [(b"x-loadtest-key", b"secret123")]})
    bad = server.Request({"type": "http", "headers": [(b"x-loadtest-key", b"wrong")]})
    none = server.Request({"type": "http", "headers": []})
    assert server._loadtest_bypass(good) is True
    assert server._loadtest_bypass(bad) is False
    assert server._loadtest_bypass(none) is False


def test_loadtest_bypass_off_when_key_unset_on_staging():
    server.APP_ENV = "staging"
    os.environ.pop("LOADTEST_KEY", None)
    req = server.Request({"type": "http", "headers": [(b"x-loadtest-key", b"anything")]})
    assert server._loadtest_bypass(req) is False


@pytest.fixture
def loadtest_client():
    @server.app.post("/__t3/device")
    async def _t3_device(_: None = Depends(server.rate_limit(3, 60))):
        return {}

    @server.app.post("/__t3/account")
    async def _t3_account(_: None = Depends(server.rate_limit(3, 60, by="account")), uid: str = Depends(server._get_verified_user_id)):
        return {"uid": uid}

    server.app.dependency_overrides[server._get_verified_user_id] = lambda: "loadtest-uid"
    server._rate_buckets.clear()
    yield TestClient(server.app)
    server.app.dependency_overrides.pop(server._get_verified_user_id, None)
    server._rate_buckets.clear()


def _headers(ip, key=None):
    h = [("X-Real-IP", ip), ("X-Forwarded-For", f"{ip}, 9.9.9.9")]
    if key:
        h.append(("X-Loadtest-Key", key))
    return h


def test_loadtest_bypass_ignored_without_staging(loadtest_client):
    """The bypass must be ignored entirely -- the per-IP limit still applies -- unless APP_ENV
    is exactly "staging", even with LOADTEST_KEY set and a matching header."""
    os.environ["LOADTEST_KEY"] = "secret123"
    server.APP_ENV = "production"
    codes = [loadtest_client.post("/__t3/device", headers=_headers("203.0.113.70", "secret123")).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_loadtest_bypass_skips_only_per_ip_limits(loadtest_client):
    os.environ["LOADTEST_KEY"] = "secret123"
    server.APP_ENV = "staging"
    # Wrong key: still limited.
    codes = [loadtest_client.post("/__t3/device", headers=_headers("203.0.113.71", "wrong")).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    # Matching key: per-IP ("device" falls back to IP with no device header) limit bypassed well
    # past the route's own cap of 3.
    server._rate_buckets.clear()
    codes = [loadtest_client.post("/__t3/device", headers=_headers("203.0.113.72", "secret123")).status_code for _ in range(10)]
    assert codes == [200] * 10
    # Per-account budget is NOT a per-IP limit -- it must stay enforced even with the bypass key.
    server._rate_buckets.clear()
    codes = [loadtest_client.post("/__t3/account", headers=_headers("203.0.113.73", "secret123")).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


# ---------------------------------------------------------------- fake text stream (_stream_qwen / _stream_deepseek)

def test_fake_stream_qwen_never_touches_real_client_and_logs_zero_cost():
    server.APP_ENV = "staging"
    os.environ["FAKE_AI_MODE"] = "true"
    os.environ["FAKE_AI_FIRST_TOKEN_MS"] = "0"
    os.environ["FAKE_AI_OUTPUT_TOKENS"] = "40"
    with Recorder() as rec:
        out = asyncio.run(_drain(server._stream_qwen(
            "SYS", [{"role": "user", "content": "what is osmosis"}], "u1", "1.2.3.4", "/chat",
            {"bill": True}, max_tokens=1400,
        )))
    assert isinstance(out, str) and out  # real _stream_qwen also yields plain str chunks
    assert "Final Answer" in out and "VISUAL_INTENT" in out
    assert len(rec.provider) == 1
    args, kwargs = rec.provider[0]
    provider, is_peak, input_tokens, output_tokens, cost, endpoint, user_id = args
    assert provider == "fake" and cost == 0.0 and endpoint == "/chat" and user_id == "u1"
    assert kwargs["cache_hit_tokens"] == 0 and kwargs["output_capped"] is False
    assert input_tokens > 0 and output_tokens > 0
    assert rec.budget == [input_tokens + output_tokens]


def test_fake_stream_deepseek_respects_max_tokens_cap():
    server.APP_ENV = "staging"
    os.environ["FAKE_AI_MODE"] = "true"
    os.environ["FAKE_AI_FIRST_TOKEN_MS"] = "0"
    os.environ["FAKE_AI_OUTPUT_TOKENS"] = "5000"  # far above max_tokens below
    with Recorder() as rec:
        asyncio.run(_drain(server._stream_deepseek(
            "SYS", [{"role": "user", "content": "x"}], "u2", "1.2.3.4", False, "/chat",
            {"bill": True}, max_tokens=100,
        )))
    args, kwargs = rec.provider[0]
    assert args[0] == "fake"
    assert args[3] <= 100  # output_tokens never exceeds max_tokens, same as a real capped reply
    assert kwargs["output_capped"] is True


def test_fake_stream_billing_skipped_when_bill_is_false():
    """billing_context["bill"] = False (stream_response sets this for clarifying/conversational
    turns) must still skip the daily-budget charge in fake mode, same as the real path."""
    server.APP_ENV = "staging"
    os.environ["FAKE_AI_MODE"] = "true"
    os.environ["FAKE_AI_FIRST_TOKEN_MS"] = "0"
    with Recorder() as rec:
        asyncio.run(_drain(server._stream_qwen("SYS", [], "u1", "1.2.3.4", "/chat", {"bill": False}, max_tokens=200)))
    assert rec.budget == []
    assert len(rec.provider) == 1  # cost/provider analytics still logged regardless of billing


# ---------------------------------------------------------------- fake Gemini media stream

def test_fake_gemini_media_never_calls_gemini_and_logs_zero_cost():
    server.APP_ENV = "staging"
    os.environ["FAKE_AI_MODE"] = "true"
    os.environ["FAKE_AI_FIRST_TOKEN_MS"] = "0"
    saved_gemini = server.gemini_client
    server.gemini_client = None  # AttributeError if the fake branch ever reaches the real call
    try:
        with Recorder() as rec:
            out = asyncio.run(_drain(server._stream_gemini_media(
                [], "image", ["f1.jpg"], "SYSTEM", "what is this diagram", "u3", "5.6.7.8",
            )))
        assert "Final Answer" in out
        assert len(out) < 1000  # short canned reply, not a full multi-paragraph text answer
        args, kwargs = rec.provider[0]
        assert args[0] == "fake" and args[4] == 0.0
        assert rec.media == [("image", out)]
    finally:
        server.gemini_client = saved_gemini


# ---------------------------------------------------------------- /title and /summarize-answer

@pytest.fixture
def title_client():
    server.app.dependency_overrides[server._get_verified_user_id] = lambda: "u1"
    original_budget = server.enforce_daily_budget
    server.enforce_daily_budget = lambda *a, **k: asyncio.sleep(0)
    yield TestClient(server.app)
    server.app.dependency_overrides.pop(server._get_verified_user_id, None)
    server.enforce_daily_budget = original_budget


def test_title_and_summarize_fake_paths_never_touch_deepseek(title_client):
    server.APP_ENV = "staging"
    os.environ["FAKE_AI_MODE"] = "true"
    os.environ["FAKE_AI_FIRST_TOKEN_MS"] = "0"
    with Recorder() as rec:
        r1 = title_client.post("/title", json={"text": "what is osmosis"})
        r2 = title_client.post("/summarize-answer", json={"text": "a long answer about osmosis"})
    assert r1.status_code == 200 and r1.json()["title"]
    assert r2.status_code == 200 and r2.json()["summary"]
    assert [a[0] for a, k in rec.provider] == ["fake", "fake"]
    assert [a[4] for a, k in rec.provider] == [0.0, 0.0]  # cost
    assert [a[5] for a, k in rec.provider] == ["/title", "/summarize-answer"]  # endpoint


# ---------------------------------------------------------------- fake embeddings

@pytest.fixture(autouse=True)
def _reset_fake_reference_cache():
    """_fake_reference_embedding_cache lives for the whole process, not per-request -- reset it
    around every test in this file so one test's fake ncert_content row never leaks into
    another's assertions."""
    saved = dict(server._fake_reference_embedding_cache)
    server._fake_reference_embedding_cache.clear()
    yield
    server._fake_reference_embedding_cache.clear()
    server._fake_reference_embedding_cache.update(saved)


class _NcertRefClient:
    """GET /rest/v1/ncert_content -> one fake "real" row (or none, if `has_row` is False);
    anything else (embedding_cache) -> empty, same as a cache miss. Counts ncert_content GETs so
    tests can assert the lookup only ever happens once (then stays cached)."""
    def __init__(self, has_row=True, column="embedding", vector=None):
        self.has_row = has_row
        self.column = column
        self.vector = vector if vector is not None else [0.5] * 1536
        self.ncert_content_gets = 0

    async def get(self, url, headers=None, params=None, **k):
        class R:
            def __init__(self, status_code, data):
                self.status_code = status_code
                self._data = data
            def json(self):
                return self._data
        if "ncert_content" in url:
            self.ncert_content_gets += 1
            rows = [{self.column: self.vector}] if self.has_row else []
            return R(200, rows)
        return R(200, [])  # embedding_cache: always a miss

    async def post(self, *a, **k):
        class R:
            status_code = 201
        return R()


def test_fake_noise_vector_shape_and_determinism():
    v1 = server._fake_noise_vector("osmosis", 1536)
    v2 = server._fake_noise_vector("osmosis", 1536)
    v3 = server._fake_noise_vector("diffusion", 1536)
    assert len(v1) == 1536
    assert v1 == v2  # reproducible across runs/retries
    assert v1 != v3
    assert all(-1.0 <= x <= 1.0 for x in v1)


@pytest.mark.parametrize("off_topic_text", [
    "who won the last cricket world cup",
    "what's the capital of Australia",
    "can you recommend a good Bollywood movie",
    "how do I change a flat tire on my car",
])
def test_fake_deterministic_vector_off_topic_uses_noise_and_skips_the_db(off_topic_text):
    client = _NcertRefClient()
    saved = server.async_client
    server.async_client = client
    try:
        vector = asyncio.run(server._fake_deterministic_vector(off_topic_text, 1536, "embedding", "en"))
    finally:
        server.async_client = saved
    assert vector == server._fake_noise_vector(off_topic_text, 1536)
    assert vector != client.vector
    assert client.ncert_content_gets == 0  # off-topic never even looks at the reference row


def test_fake_deterministic_vector_on_topic_matches_the_real_reference_row():
    client = _NcertRefClient(vector=[0.25] * 1536)
    saved = server.async_client
    server.async_client = client
    try:
        v1 = asyncio.run(server._fake_deterministic_vector("what is osmosis", 1536, "embedding", "en"))
        v2 = asyncio.run(server._fake_deterministic_vector("explain photosynthesis", 1536, "embedding", "en"))
    finally:
        server.async_client = saved
    assert v1 == client.vector
    assert v2 == client.vector  # every on-topic query anchors to the SAME real row, by design
    assert client.ncert_content_gets == 1  # looked up once, then reused from cache


def test_fake_reference_embedding_falls_back_to_noise_when_this_env_has_none():
    client = _NcertRefClient(has_row=False)
    saved = server.async_client
    server.async_client = client
    try:
        vector = asyncio.run(server._fake_deterministic_vector("what is osmosis", 1536, "embedding", "en"))
    finally:
        server.async_client = saved
    assert vector == server._fake_noise_vector("what is osmosis", 1536)
    assert client.ncert_content_gets == 1


def test_fake_reference_embedding_cached_across_calls_even_on_errors():
    client = _NcertRefClient(vector=[0.9] * 3072, column="embedding_gemini")
    saved = server.async_client
    server.async_client = client
    try:
        asyncio.run(server._fake_reference_embedding("embedding_gemini", "hi"))
        asyncio.run(server._fake_reference_embedding("embedding_gemini", "hi"))
        asyncio.run(server._fake_reference_embedding("embedding_gemini", "hi"))
    finally:
        server.async_client = saved
    assert client.ncert_content_gets == 1


def test_get_embedding_fake_mode_on_topic_returns_real_reference():
    server.APP_ENV = "staging"
    os.environ["FAKE_EMBEDDINGS"] = "true"
    client = _NcertRefClient(vector=[0.4] * 1536)
    saved_async_client, saved_openai = server.async_client, server.openai_async_client
    server.async_client = client
    server.openai_async_client = None  # AttributeError if the fake branch skips through
    try:
        embedding = asyncio.run(server.get_embedding("what is osmosis"))
    finally:
        server.async_client, server.openai_async_client = saved_async_client, saved_openai
    assert embedding == client.vector


def test_get_embedding_fake_mode_off_topic_returns_noise_not_reference():
    server.APP_ENV = "staging"
    os.environ["FAKE_EMBEDDINGS"] = "true"
    client = _NcertRefClient(vector=[0.4] * 1536)
    saved_async_client, saved_openai = server.async_client, server.openai_async_client
    server.async_client = client
    server.openai_async_client = None
    try:
        embedding = asyncio.run(server.get_embedding("who won the last cricket world cup"))
    finally:
        server.async_client, server.openai_async_client = saved_async_client, saved_openai
    assert embedding != client.vector
    assert embedding == server._fake_noise_vector("who won the last cricket world cup", 1536)


def test_get_embedding_fake_mode_skips_openai():
    server.APP_ENV = "staging"
    os.environ["FAKE_EMBEDDINGS"] = "true"
    saved_async_client = server.async_client

    class _EmptyCacheClient:
        async def get(self, *a, **k):
            class R:
                status_code = 200
                def json(self):
                    return []
            return R()

        async def post(self, *a, **k):
            class R:
                status_code = 201
            return R()

    server.async_client = _EmptyCacheClient()
    server.openai_async_client = None  # AttributeError if the fake branch skips through
    try:
        embedding = asyncio.run(server.get_embedding("what is osmosis"))
    finally:
        server.async_client = saved_async_client
    assert len(embedding) == 1536


def test_loadtest_tool_question_pools_match_servers_own_off_topic_classifier():
    """Cross-check against loadtest/loadtest.py's own QUESTIONS/OFFTOPIC_QUESTIONS pools: every
    OFFTOPIC_QUESTIONS entry must trip server.py's _is_off_topic_pyq_query (the same classifier
    _fake_deterministic_vector reads), and no QUESTIONS entry may -- otherwise the loadtest tool's
    85/15 split wouldn't actually exercise FAKE_EMBEDDINGS' two modes the way it looks like it
    does."""
    import importlib.util
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "loadtest", "loadtest.py")
    spec = importlib.util.spec_from_file_location("loadtest_script_xcheck", script_path)
    lt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lt)
    for q in lt.OFFTOPIC_QUESTIONS:
        assert server._is_off_topic_pyq_query(q), f"not recognized as off-topic: {q!r}"
    for q in lt.QUESTIONS:
        assert not server._is_off_topic_pyq_query(q), f"wrongly recognized as off-topic: {q!r}"


def test_loadtest_tool_cache_key_hashing_matches_servers_own():
    """loadtest.py's _normalize_for_cache_key/_question_hash duplicate server.py's
    normalize_for_cache_key + get_embedding's own sha256-of-that hashing (see
    _purge_loadtest_embedding_cache's docstring for why it isn't just imported from server.py
    instead) -- this cross-check is what keeps that duplicate from silently drifting out of sync
    and purging the wrong (or no) embedding_cache rows."""
    import hashlib
    import importlib.util
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "loadtest", "loadtest.py")
    spec = importlib.util.spec_from_file_location("loadtest_script_xcheck2", script_path)
    lt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lt)
    for q in lt.QUESTIONS + lt.OFFTOPIC_QUESTIONS:
        expected = hashlib.sha256(server.normalize_for_cache_key(q).encode()).hexdigest()
        assert lt._question_hash(q) == expected, f"hash mismatch for {q!r}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
