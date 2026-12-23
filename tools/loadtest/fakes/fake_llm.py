"""Local stand-in for the DeepSeek (Anthropic-compatible) and Qwen (OpenAI-compatible) streaming
chat APIs, plus OpenAI's embeddings endpoint -- used only by the local /chat load test (see
tools/loadtest/README.md). Never talks to a real provider: server.py's real anthropic/openai SDK
clients are redirected here by overriding their base_url (see ../app.py), so this speaks each
provider's actual wire protocol (SSE framing included) rather than mocking SDK objects in Python.

Per-request timing: first token after a random LOADTEST_FIRST_TOKEN_MIN_MS..MAX_MS delay, then the
rest of the answer streamed over a random LOADTEST_TOTAL_MIN_S..MAX_S total duration -- both drawn
fresh per request, matching the load test's own spec (0.5-3s first token, 5-25s total). With
probability LOADTEST_FAILURE_RATE, the call fails instead: ~70% of failures happen before any
token is sent (a connection-time 429, the case a caller can safely retry on a fallback provider),
~30% partway through an already-started stream (a dropped connection after some content was already
sent, which callers must NOT blindly retry on another provider).
"""
import asyncio
import json
import os
import random
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()

FIRST_TOKEN_MIN_S = float(os.environ.get("LOADTEST_FIRST_TOKEN_MIN_MS", "500")) / 1000.0
FIRST_TOKEN_MAX_S = float(os.environ.get("LOADTEST_FIRST_TOKEN_MAX_MS", "3000")) / 1000.0
TOTAL_MIN_S = float(os.environ.get("LOADTEST_TOTAL_MIN_S", "5"))
TOTAL_MAX_S = float(os.environ.get("LOADTEST_TOTAL_MAX_S", "25"))
FAILURE_RATE = float(os.environ.get("LOADTEST_FAILURE_RATE", "0"))
EMBED_DELAY_MIN_S = float(os.environ.get("LOADTEST_EMBED_DELAY_MIN_MS", "20")) / 1000.0
EMBED_DELAY_MAX_S = float(os.environ.get("LOADTEST_EMBED_DELAY_MAX_MS", "80")) / 1000.0

_WORD = "answer "
# Words per SSE delta. Deliberately coarser than a real token-by-token stream (DeepSeek/Qwen
# typically delta every few tokens) -- at the concurrencies this harness runs, the SSE/asyncio
# event rate itself (not the Python-level per-chunk work) is what drives the generator's own CPU
# use on a single-process Windows/Proactor event loop, confirmed live: raising this from 8 to 24
# measurably cut the generator's own cpu_percent at the same concurrency. The first-token delay
# and total duration this produces (the two things that actually matter for finding the server's
# concurrency ceiling) are unaffected either way -- only the number of intermediate chunks is.
_CHUNK_WORDS = int(os.environ.get("LOADTEST_CHUNK_WORDS", "24"))
# ~output tokens/sec a real DeepSeek/Qwen-Flash stream produces -- used only to size how much
# fake text a given total-duration budget should contain, so the chunk cadence looks realistic.
_WORDS_PER_SECOND = 28


def _roll_failure() -> str:
    """Returns "connect", "midstream", or "" (no failure) for one call, per FAILURE_RATE."""
    if random.random() >= FAILURE_RATE:
        return ""
    return "connect" if random.random() < 0.7 else "midstream"


def _plan_stream(total_duration_s: float):
    """(first_token_delay_s, [(chunk_text, inter_chunk_delay_s), ...]) for one streamed answer."""
    first_delay = random.uniform(FIRST_TOKEN_MIN_S, FIRST_TOKEN_MAX_S)
    remaining = max(0.5, total_duration_s - first_delay)
    total_words = max(_CHUNK_WORDS, int(remaining * _WORDS_PER_SECOND))
    parts = []
    sent = 0
    while sent < total_words:
        n = min(_CHUNK_WORDS, total_words - sent)
        parts.append(_WORD * n)
        sent += n
    per_chunk_delay = remaining / max(1, len(parts))
    return first_delay, [(p, per_chunk_delay) for p in parts], total_words


@app.post("/v1/messages")
async def anthropic_messages(request: Request):
    """DeepSeek's Anthropic-compatible /v1/messages -- streaming and non-streaming."""
    body = await request.json()
    stream = bool(body.get("stream"))
    total_duration = random.uniform(TOTAL_MIN_S, TOTAL_MAX_S)
    input_tokens = 1800  # stand-in for a real NCERT-laden system prompt
    failure = _roll_failure()

    if not stream:
        if failure:
            return JSONResponse({"type": "error", "error": {"type": "rate_limit_error", "message": "loadtest-induced 429"}}, status_code=429)
        first_delay, chunks, output_tokens = _plan_stream(total_duration)
        await asyncio.sleep(first_delay + sum(d for _, d in chunks))
        text = "".join(c for c, _ in chunks).strip()
        return JSONResponse({
            "id": f"msg_{uuid.uuid4().hex[:24]}", "type": "message", "role": "assistant",
            "model": body.get("model", "deepseek-flash"),
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        })

    if failure == "connect":
        return JSONResponse({"type": "error", "error": {"type": "rate_limit_error", "message": "loadtest-induced 429"}}, status_code=429)

    async def gen():
        first_delay, chunks, output_tokens = _plan_stream(total_duration)
        await asyncio.sleep(first_delay)
        msg_id = f"msg_{uuid.uuid4().hex[:24]}"
        yield "event: message_start\n"
        yield "data: " + json.dumps({
            "type": "message_start",
            "message": {
                "id": msg_id, "type": "message", "role": "assistant", "content": [],
                "model": body.get("model", "deepseek-flash"), "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": input_tokens, "output_tokens": 0},
            },
        }) + "\n\n"
        yield "event: content_block_start\n"
        yield "data: " + json.dumps({
            "type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""},
        }) + "\n\n"

        mid_fail_at = random.randint(1, max(1, len(chunks) - 1)) if (failure == "midstream" and len(chunks) > 1) else None
        for i, (part, delay) in enumerate(chunks):
            await asyncio.sleep(delay)
            if mid_fail_at is not None and i >= mid_fail_at:
                return  # connection drops mid-stream -- no clean message_stop, same as a real cut
            yield "event: content_block_delta\n"
            yield "data: " + json.dumps({
                "type": "content_block_delta", "index": 0,
                "delta": {"type": "text_delta", "text": part},
            }) + "\n\n"

        yield "event: content_block_stop\n"
        yield "data: " + json.dumps({"type": "content_block_stop", "index": 0}) + "\n\n"
        yield "event: message_delta\n"
        yield "data: " + json.dumps({
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": output_tokens},
        }) + "\n\n"
        yield "event: message_stop\n"
        yield "data: " + json.dumps({"type": "message_stop"}) + "\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/chat/completions")
async def openai_chat_completions(request: Request):
    """Qwen's OpenAI-compatible /chat/completions -- streaming and non-streaming."""
    body = await request.json()
    stream = bool(body.get("stream"))
    model = body.get("model", "qwen-flash")
    prompt_tokens = 1800
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())
    total_duration = random.uniform(TOTAL_MIN_S, TOTAL_MAX_S)
    failure = _roll_failure()

    if not stream:
        if failure:
            return JSONResponse({"error": {"message": "loadtest-induced 429", "type": "rate_limit_error"}}, status_code=429)
        first_delay, chunks, output_tokens = _plan_stream(total_duration)
        await asyncio.sleep(first_delay + sum(d for _, d in chunks))
        text = "".join(c for c, _ in chunks).strip()
        return JSONResponse({
            "id": completion_id, "object": "chat.completion", "created": created, "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": output_tokens,
                      "total_tokens": prompt_tokens + output_tokens},
        })

    if failure == "connect":
        return JSONResponse({"error": {"message": "loadtest-induced 429", "type": "rate_limit_error"}}, status_code=429)

    want_usage = bool((body.get("stream_options") or {}).get("include_usage"))

    async def gen():
        first_delay, chunks, output_tokens = _plan_stream(total_duration)
        await asyncio.sleep(first_delay)

        def _frame(choices, usage=None):
            payload = {"id": completion_id, "object": "chat.completion.chunk", "created": created,
                       "model": model, "choices": choices}
            if usage is not None:
                payload["usage"] = usage
            return "data: " + json.dumps(payload) + "\n\n"

        yield _frame([{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}])
        mid_fail_at = random.randint(1, max(1, len(chunks) - 1)) if (failure == "midstream" and len(chunks) > 1) else None
        for i, (part, delay) in enumerate(chunks):
            await asyncio.sleep(delay)
            if mid_fail_at is not None and i >= mid_fail_at:
                return
            yield _frame([{"index": 0, "delta": {"content": part}, "finish_reason": None}])
        yield _frame([{"index": 0, "delta": {}, "finish_reason": "stop"}])
        if want_usage:
            yield _frame([], usage={"prompt_tokens": prompt_tokens, "completion_tokens": output_tokens,
                                     "total_tokens": prompt_tokens + output_tokens})
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/embeddings")
async def openai_embeddings(request: Request):
    body = await request.json()
    inputs = body.get("input")
    n = len(inputs) if isinstance(inputs, list) else 1
    await asyncio.sleep(random.uniform(EMBED_DELAY_MIN_S, EMBED_DELAY_MAX_S))
    data = [{"object": "embedding", "index": i, "embedding": [0.001 * j for j in range(8)]} for i in range(n)]
    return JSONResponse({
        "object": "list", "data": data, "model": body.get("model", "text-embedding-3-small"),
        "usage": {"prompt_tokens": 8, "total_tokens": 8},
    })
