"""Local stand-in for the DeepSeek (Anthropic-compatible) and Qwen (OpenAI-compatible) streaming
APIs, plus OpenAI embeddings, used only by the local load test harness. Never talks to a real
provider. Timing is tuned to the load test spec: first token ~600ms after the request, then
~800 output tokens streamed over ~6 seconds; embeddings answer after ~80ms.
"""
import asyncio
import json
import os
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()

FIRST_TOKEN_S = int(os.environ.get("FAKE_LLM_FIRST_TOKEN_MS", "600")) / 1000.0
TOTAL_TOKENS = int(os.environ.get("FAKE_LLM_TOTAL_TOKENS", "800"))
STREAM_DURATION_S = float(os.environ.get("FAKE_LLM_DURATION_S", "6"))
EMBED_DELAY_S = int(os.environ.get("FAKE_EMBED_DELAY_MS", "80")) / 1000.0

_WORD = "answer "
_CHUNK_WORDS = 8  # tokens per SSE delta; keeps event count reasonable at high concurrency


def _chunks(total_tokens: int, chunk_size: int):
    sent = 0
    while sent < total_tokens:
        n = min(chunk_size, total_tokens - sent)
        yield _WORD * n
        sent += n


@app.post("/v1/messages")
async def anthropic_messages(request: Request):
    body = await request.json()
    stream = bool(body.get("stream"))
    max_tokens = min(int(body.get("max_tokens") or TOTAL_TOKENS), TOTAL_TOKENS)
    input_tokens = 1800  # rough stand-in for a real NCERT-laden system prompt

    if not stream:
        await asyncio.sleep(FIRST_TOKEN_S)
        text = (_WORD * max_tokens).strip()
        return JSONResponse({
            "id": f"msg_{uuid.uuid4().hex[:24]}", "type": "message", "role": "assistant",
            "model": body.get("model", "deepseek-flash"),
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": max_tokens},
        })

    async def gen():
        await asyncio.sleep(FIRST_TOKEN_S)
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

        parts = list(_chunks(max_tokens, _CHUNK_WORDS))
        per_chunk = STREAM_DURATION_S / max(1, len(parts))
        for part in parts:
            await asyncio.sleep(per_chunk)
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
            "usage": {"output_tokens": max_tokens},
        }) + "\n\n"
        yield "event: message_stop\n"
        yield "data: " + json.dumps({"type": "message_stop"}) + "\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/chat/completions")
async def openai_chat_completions(request: Request):
    body = await request.json()
    stream = bool(body.get("stream"))
    max_tokens = min(int(body.get("max_tokens") or TOTAL_TOKENS), TOTAL_TOKENS)
    model = body.get("model", "qwen-flash")
    prompt_tokens = 1800
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())

    if not stream:
        await asyncio.sleep(FIRST_TOKEN_S)
        text = (_WORD * max_tokens).strip()
        return JSONResponse({
            "id": completion_id, "object": "chat.completion", "created": created, "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": max_tokens,
                      "total_tokens": prompt_tokens + max_tokens},
        })

    want_usage = bool((body.get("stream_options") or {}).get("include_usage"))

    async def gen():
        await asyncio.sleep(FIRST_TOKEN_S)

        def _frame(choices, usage=None):
            payload = {"id": completion_id, "object": "chat.completion.chunk", "created": created,
                       "model": model, "choices": choices}
            if usage is not None:
                payload["usage"] = usage
            return "data: " + json.dumps(payload) + "\n\n"

        yield _frame([{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}])
        parts = list(_chunks(max_tokens, _CHUNK_WORDS))
        per_chunk = STREAM_DURATION_S / max(1, len(parts))
        for part in parts:
            await asyncio.sleep(per_chunk)
            yield _frame([{"index": 0, "delta": {"content": part}, "finish_reason": None}])
        yield _frame([{"index": 0, "delta": {}, "finish_reason": "stop"}])
        if want_usage:
            yield _frame([], usage={"prompt_tokens": prompt_tokens, "completion_tokens": max_tokens,
                                     "total_tokens": prompt_tokens + max_tokens})
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/embeddings")
async def openai_embeddings(request: Request):
    body = await request.json()
    inputs = body.get("input")
    n = len(inputs) if isinstance(inputs, list) else 1
    await asyncio.sleep(EMBED_DELAY_S)
    data = [{"object": "embedding", "index": i, "embedding": [0.001 * j for j in range(8)]} for i in range(n)]
    return JSONResponse({
        "object": "list", "data": data, "model": body.get("model", "text-embedding-3-small"),
        "usage": {"prompt_tokens": 8, "total_tokens": 8},
    })


# Defense in depth only: this test's traffic never attaches images/PDFs, so the real code never
# calls Gemini, but the client is patched to point here too (see harness/boot.py) so that even an
# unexpected call never reaches the real Gemini API with a bogus key.
@app.post("/{full_path:path}")
async def gemini_catchall(full_path: str, request: Request):
    await asyncio.sleep(EMBED_DELAY_S)
    if "embedContent" in full_path:
        return JSONResponse({"embedding": {"values": [0.001 * j for j in range(8)]}})
    return JSONResponse({})
