"""normalize_for_cache_key (server.py) -- the embedding_cache-only text normalization used to
build question_hash. Pure function, no I/O: no Supabase/FastAPI mocking needed, just server.py's
own conftest.py dummy env vars so `import server` succeeds.

Run with: python test_embedding_cache_key.py
Plain pass/fail harness like test_client_ip.py.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
# conftest.py sets dummy provider/Supabase env vars at import time -- must run before `import
# server` below, which otherwise fails to construct its provider clients. Under plain pytest
# this happens automatically (conftest.py loads before any test module); imported explicitly
# here too so `python test_embedding_cache_key.py` standalone works the same way.
from conftest import assert_no_new_check_failures
import server

_passed = []
_failed = []


# pytest-only: lets these same test_ functions (written for, and still runnable via, `python
# test_embedding_cache_key.py`'s __main__ below) also fail under plain `pytest` when a check()
# call fails -- see test_rate_limits.py's identical `fake` fixture for the same pattern.
@pytest.fixture
def _checked():
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


def norm(text):
    return server.normalize_for_cache_key(text)


# ---------- pairs that MUST merge (same normalized key) ----------
MUST_MERGE = [
    ("extra internal spaces", "What  is   photosynthesis", "What is photosynthesis"),
    ("newline vs space", "What is photosynthesis\nin plants", "What is photosynthesis in plants"),
    ("tab vs space", "What is photosynthesis\tin plants", "What is photosynthesis in plants"),
    ("trailing question mark", "What is photosynthesis?", "What is photosynthesis"),
    ("trailing period", "What is photosynthesis.", "What is photosynthesis"),
    ("trailing space then question mark", "What is photosynthesis ?", "What is photosynthesis"),
    ("repeated trailing punctuation", "What is photosynthesis??", "What is photosynthesis"),
    ("mixed trailing punctuation and spaces", "What is photosynthesis . ?", "What is photosynthesis"),
    ("leading and trailing whitespace", "  What is photosynthesis  ", "What is photosynthesis"),
    ("trailing exclamation", "Explain this now!", "Explain this now"),
    # Direct test of "NFC, not NFKC": a precomposed accented letter and its canonically
    # equivalent base+combining-mark decomposition must normalize to the same key -- this is
    # exactly what NFC composition is for (not an NFKC-only effect).
    ("NFC composes combining marks", "caf\u00e9", "cafe\u0301"),
]

# ---------- pairs that must NOT merge (different normalized keys) ----------
MUST_NOT_MERGE = [
    ("Co vs CO (case preserved)", "Co is a transition metal", "CO is a toxic gas"),
    ("No vs NO (case preserved)", "No, that option is wrong", "NO is a diatomic gas"),
    ("H2O vs H2O2 (digits preserved)", "The formula is H2O", "The formula is H2O2"),
    ("x^2 vs x2 (not touched)", "Simplify x^2 + 1", "Simplify x2 + 1"),
    ("CH3-CH2 vs CH3CH2 (hyphen preserved)", "Structure of CH3-CH2-OH", "Structure of CH3CH2-OH"),
    ("different digits", "The answer is 5", "The answer is 6"),
    # The spec's own NFKC-danger example: a real superscript-two codepoint must NOT fold onto
    # the plain digit "2" the way NFKC (not NFC) would.
    ("superscript \u00b2 vs digit 2 (NFC must not fold this -- NFKC would)", "Simplify x\u00b2", "Simplify x2"),
    # Devanagari: a short-i matra (\u093f) vs a long-ii matra (\u0940) on the same consonant --
    # genuinely different vowels, must stay genuinely different cache keys.
    ("Devanagari: different matras", "\u0915\u093f\u0924\u093e\u092c", "\u0915\u0940\u0924\u093e\u092c"),
]


def test_must_merge(_checked):
    print("\n# pairs that must produce the same normalized key")
    for label, a, b in MUST_MERGE:
        check(label, norm(a) == norm(b), f"{norm(a)!r} != {norm(b)!r}")


def test_must_not_merge(_checked):
    print("\n# pairs that must produce different normalized keys")
    for label, a, b in MUST_NOT_MERGE:
        check(label, norm(a) != norm(b), f"both normalized to {norm(a)!r}")


def test_embedding_input_untouched(_checked):
    """get_embedding must still compute the embedding from the ORIGINAL text -- only the
    cache-lookup hash changes. Patches the embedding_cache HTTP calls and the embeddings.create
    call to capture what each actually receives, forcing a cache miss so both paths run."""
    import asyncio
    import hashlib
    import types

    captured = {}

    class FakeResp:
        def __init__(self, status_code=200, body=None):
            self.status_code = status_code
            self._body = body if body is not None else []

        def json(self):
            return self._body

    async def fake_get(url, headers=None, **kwargs):
        return FakeResp(200, [])  # always a cache miss

    async def fake_post(url, headers=None, json=None, **kwargs):
        captured["cache_write_hash"] = json["question_hash"]
        return FakeResp(201, [])

    class FakeEmbeddings:
        async def create(self, model, input):
            captured["embedding_input"] = input
            return types.SimpleNamespace(data=[types.SimpleNamespace(embedding=[0.1, 0.2, 0.3])])

    class FakeOpenAI:
        embeddings = FakeEmbeddings()

    real_async_client, real_openai_client = server.async_client, server.openai_async_client
    server.async_client = types.SimpleNamespace(get=fake_get, post=fake_post)
    server.openai_async_client = FakeOpenAI()

    async def _run(raw_text):
        result = await server.get_embedding(raw_text)
        # get_embedding fires the cache write via asyncio.create_task (fire-and-forget) -- yield
        # back to the loop a couple of times so that task actually runs before we inspect it.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return result

    try:
        raw_text = "  What is   Photosynthesis??  "
        embedding = asyncio.run(_run(raw_text))
        check("embedding call received the ORIGINAL, un-normalized text",
              captured.get("embedding_input") == raw_text, repr(captured.get("embedding_input")))
        expected_hash = hashlib.sha256(norm(raw_text).encode()).hexdigest()
        check("cache write used the NORMALIZED hash",
              captured.get("cache_write_hash") == expected_hash, captured.get("cache_write_hash"))
        check("embedding itself returned unchanged", embedding == [0.1, 0.2, 0.3], str(embedding))
    finally:
        server.async_client, server.openai_async_client = real_async_client, real_openai_client


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_must_merge(None)
    test_must_not_merge(None)
    test_embedding_input_untouched(None)
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
