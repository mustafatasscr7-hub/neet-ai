"""Fakes for the Gemini SDK surface server.py's /chat image/PDF branch calls directly through the
`google-genai` client object: generate_content_stream (the actual answer), files.upload/.get (the
PDF Files API), and caches.create (the shared-system-prompt cache). Unlike fake_llm.py, these are
NOT wired up by redirecting the SDK's base_url: google-genai's resumable file-upload and SSE
streaming wire protocols are nontrivial to reproduce faithfully, and the payoff for doing so here
is low (DeepSeek/Qwen -- the dominant text-doubt path -- already get full wire-protocol fidelity
via fake_llm.py). Instead, the methods actually called are monkeypatched directly on the live
`gemini_client` object, inside this launcher process only, after `import server` -- server.py
itself is never touched. This still exercises every bit of server.py's own real logic around the
call (retry-once wrapping, usage/cost logging, Files-API polling, cache validity/TTL bookkeeping) --
only the one outbound network call per helper is replaced.

Uses the same LOADTEST_FIRST_TOKEN_*/LOADTEST_TOTAL_*/LOADTEST_FAILURE_RATE env vars as
fake_llm.py, so an image/PDF doubt gets the same configured latency/failure behaviour as a text
one.
"""
import asyncio
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

FIRST_TOKEN_MIN_S = float(os.environ.get("LOADTEST_FIRST_TOKEN_MIN_MS", "500")) / 1000.0
FIRST_TOKEN_MAX_S = float(os.environ.get("LOADTEST_FIRST_TOKEN_MAX_MS", "3000")) / 1000.0
TOTAL_MIN_S = float(os.environ.get("LOADTEST_TOTAL_MIN_S", "5"))
TOTAL_MAX_S = float(os.environ.get("LOADTEST_TOTAL_MAX_S", "25"))
FAILURE_RATE = float(os.environ.get("LOADTEST_FAILURE_RATE", "0"))

_WORD = "answer "
_CHUNK_WORDS = int(os.environ.get("LOADTEST_CHUNK_WORDS", "24"))  # see fake_llm.py's own comment
_WORDS_PER_SECOND = 28


def _roll_failure() -> str:
    if random.random() >= FAILURE_RATE:
        return ""
    return "connect" if random.random() < 0.7 else "midstream"


def _plan_stream(total_duration_s: float):
    first_delay = random.uniform(FIRST_TOKEN_MIN_S, FIRST_TOKEN_MAX_S)
    remaining = max(0.5, total_duration_s - first_delay)
    total_words = max(_CHUNK_WORDS, int(remaining * _WORDS_PER_SECOND))
    parts, sent = [], 0
    while sent < total_words:
        n = min(_CHUNK_WORDS, total_words - sent)
        parts.append(_WORD * n)
        sent += n
    per_chunk_delay = remaining / max(1, len(parts))
    return first_delay, [(p, per_chunk_delay) for p in parts], total_words


class _FakeGeminiAPIError(Exception):
    """Stands in for google.genai.errors.APIError (a 429) -- server.py's media path only ever
    checks `except Exception`, so the exact type doesn't matter for control flow, only that
    raising it looks like a real provider failure in logs/Sentry."""


async def _fake_generate_content_stream(*, model, contents, config=None, **_):
    failure = _roll_failure()
    total_duration = random.uniform(TOTAL_MIN_S, TOTAL_MAX_S)
    if failure == "connect":
        raise _FakeGeminiAPIError("loadtest-induced 429")

    async def gen():
        first_delay, chunks, output_tokens = _plan_stream(total_duration)
        await asyncio.sleep(first_delay)
        mid_fail_at = random.randint(1, max(1, len(chunks) - 1)) if (failure == "midstream" and len(chunks) > 1) else None
        prompt_tokens = 1800
        for i, (part, delay) in enumerate(chunks):
            await asyncio.sleep(delay)
            if mid_fail_at is not None and i >= mid_fail_at:
                raise _FakeGeminiAPIError("loadtest-induced mid-stream drop")
            is_last = i == len(chunks) - 1
            usage = SimpleNamespace(
                prompt_token_count=prompt_tokens,
                candidates_token_count=sum(len(p.split()) for p, _ in chunks[: i + 1]),
                cached_content_token_count=0,
            ) if is_last else None
            yield SimpleNamespace(text=part, usage_metadata=usage)

    return gen()


async def _fake_files_upload(*, file=None, config=None, **_):
    name = f"files/loadtest-{uuid.uuid4().hex[:16]}"
    return SimpleNamespace(
        name=name,
        uri=f"https://loadtest.local/{name}",
        state=SimpleNamespace(name="ACTIVE"),
        expiration_time=datetime.now(timezone.utc) + timedelta(hours=1),
        error=None,
    )


async def _fake_files_get(*, name, **_):
    return SimpleNamespace(
        name=name,
        uri=f"https://loadtest.local/{name}",
        state=SimpleNamespace(name="ACTIVE"),
        expiration_time=datetime.now(timezone.utc) + timedelta(hours=1),
        error=None,
    )


async def _fake_caches_create(*, model, config=None, **_):
    return SimpleNamespace(
        name=f"cachedContents/loadtest-{uuid.uuid4().hex[:16]}",
        expire_time=datetime.now(timezone.utc) + timedelta(hours=1),
        usage_metadata=SimpleNamespace(total_token_count=1200),
    )


def install(server):
    """Patches the already-constructed `server.gemini_client` in place. Must run after
    `import server` (module import order), and before the app actually starts serving (lifespan
    hasn't run yet at that point, so nothing has touched these methods for real)."""
    server.gemini_client.aio.models.generate_content_stream = _fake_generate_content_stream
    server.gemini_client.aio.files.upload = _fake_files_upload
    server.gemini_client.aio.files.get = _fake_files_get
    server.gemini_client.aio.caches.create = _fake_caches_create

    # genai_types.FileState.PROCESSING/.FAILED comparisons in _upload_pdf_to_gemini_files use
    # real enum members -- our fake state's .name == "ACTIVE" already fails both comparisons
    # (PROCESSING/FAILED) via normal enum inequality, so the upload loop exits on its first check
    # without any further patching needed there.

    async def _no_real_geoip_download(month: str):
        # The ONE real external network call server.py's startup can make that has nothing to do
        # with Supabase/providers (GEOIP_DB_URL is a hardcoded real db-ip.com domain) -- blocked
        # outright so this harness never reaches the real internet, matching every other provider
        # here. Degrades exactly like a real download failure already does: "Unknown" location on
        # the Active Sessions list, never touched by /chat itself.
        return None

    server._download_geoip_db = _no_real_geoip_download
