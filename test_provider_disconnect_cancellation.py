"""Regression test for the 2026-12-31 disconnect-handling investigation (Task C): when a
student's connection drops mid-answer, does the provider call (_stream_qwen/_stream_deepseek/
_stream_gemini_media) actually get CANCELLED, or does it keep running (and billing) to the end?

Investigation found this already works correctly, with no code change needed:
  1. A real client disconnect (reproduced live with a hard-RST socket close against a minimal
     FastAPI/Starlette/uvicorn app, not simulated) drives an asyncio.CancelledError into whatever
     await the streaming generator is currently sitting on, within milliseconds -- confirmed by a
     generator's own `finally:` print firing immediately, not after its next scheduled chunk.
  2. Each provider SDK's own streaming object (openai.AsyncStream, anthropic's
     AsyncMessageStream/AsyncMessageStreamManager, google-genai's async_request_streamed) has its
     OWN try/finally or __aexit__ that closes the underlying httpx connection on exactly this
     kind of cancellation -- confirmed by reading each SDK's installed source directly, not
     assumed.
  3. _stream_qwen/_stream_deepseek/_stream_gemini_media never asyncio.shield() or otherwise
     insulate the provider call from that cancellation, so it propagates all the way through
     unmodified.

This file is the regression guard for (3) -- the one part of this chain that's actually OUR code,
and the one a future change could silently break (e.g. by wrapping a provider call in
asyncio.shield(), or detaching it via asyncio.create_task() without awaiting it). (1) and (2) are
third-party/framework behavior already confirmed directly against the installed packages, not
something this repo's own test suite should be re-verifying against vendor internals.

Each fake stream yields one real chunk, then hangs forever (awaits an Event that's never set) --
exactly where a real disconnect's CancelledError lands, per the live repro above -- so the test
can cancel the outer task at that exact point and assert:
  - the task really did end in CancelledError (not silently swallowed into a normal return);
  - the fake's own close/__aexit__ was reached (our generator's cleanup path was actually
    exercised, not skipped over by the cancellation);
  - no student-facing charge was committed to the deferred billing_context -- it is never
    reached at all, since the provider call itself never reaches its own "yield everything, then
    log/bill" tail.

Run with: python test_provider_disconnect_cancellation.py
Fully offline: every provider call is a fake, same shapes as test_dropped_answer_billing.py /
test_cost_fixes.py. No real network call.
"""
import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server

import pytest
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


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


async def _run_until_first_chunk_then_cancel(agen):
    """Starts consuming an async generator in its own Task, waits for it to yield its first
    chunk (so we know the underlying fake provider call is genuinely in flight, sitting at the
    exact await a real disconnect would interrupt), cancels the task, and returns it (already
    awaited, so the caller can inspect its exception)."""
    first_chunk_seen = asyncio.Event()
    chunks = []

    async def consume():
        async for chunk in agen:
            chunks.append(chunk)
            first_chunk_seen.set()

    task = asyncio.ensure_future(consume())
    await asyncio.wait_for(first_chunk_seen.wait(), timeout=5)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return task, chunks


class HangingQwenStream:
    def __init__(self, text):
        self.text = text
        self.closed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        try:
            delta = SimpleNamespace(content=self.text)
            yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)
            await asyncio.Event().wait()  # hangs until the consumer's task is cancelled
        finally:
            self.closed = True


class FakeQwenClient:
    def __init__(self, stream):
        self.stream = stream
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        return self.stream


class HangingDeepSeekManager:
    """Mirrors anthropic's AsyncMessageStreamManager shape closely enough for _stream_deepseek:
    used as `async with client.messages.stream(...) as stream:`, with `stream.text_stream` an
    async generator and `stream.get_final_message()` an async method."""
    def __init__(self, text):
        self.text = text
        self.aexited = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.aexited = True
        return False

    @property
    def text_stream(self):
        async def gen():
            yield self.text
            await asyncio.Event().wait()
        return gen()

    async def get_final_message(self):
        # Never actually reached in the cancellation scenario below -- the hang happens inside
        # the `async for text_chunk in stream.text_stream:` loop, before this would ever run.
        raise AssertionError("get_final_message() should not be reached when cancelled mid-stream")


class FakeDeepSeekClient:
    def __init__(self, manager):
        self.manager = manager
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, **kw):
        return self.manager


class HangingGeminiChunkStream:
    def __init__(self, text):
        self.text = text
        self.aclosed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        try:
            yield SimpleNamespace(text=self.text, usage_metadata=None, candidates=[SimpleNamespace(finish_reason=None)])
            await asyncio.Event().wait()
        finally:
            self.aclosed = True


def _patch_gemini_for_media(stream):
    """_stream_gemini_media calls gemini_client.aio.models.generate_content_stream(...) via
    _with_retry_once(_start_stream) -- faking the whole aio.models.generate_content_stream
    surface, same shape test_dropped_answer_billing.py's own _patch_gemini helper uses."""
    async def generate_content_stream(**kw):
        return stream
    models = SimpleNamespace(generate_content_stream=generate_content_stream)
    return SimpleNamespace(aio=SimpleNamespace(models=models))


def test_stream_qwen_cancelled_mid_stream_propagates_and_closes_the_underlying_stream():
    print("\n# _stream_qwen: a disconnect-shaped cancellation mid-stream propagates out, and the fake stream's cleanup ran")

    async def body():
        saved = server.qwen_async_client
        hanging = HangingQwenStream("partial answer")
        server.qwen_async_client = FakeQwenClient(hanging)
        try:
            billing_context = {"bill": True, "charge_sink": {}}
            agen = server._stream_qwen("sys", [{"role": "user", "content": "q"}], "u1", "1.2.3.4", "/chat", billing_context=billing_context)
            task, chunks = await _run_until_first_chunk_then_cancel(agen)
            check("the first (and only) chunk was the partial answer text", chunks == ["partial answer"], chunks)
            check("the task really ended in CancelledError, not a normal return", task.cancelled())
            check("the fake Qwen stream's own cleanup (finally: self.closed = True) ran", hanging.closed)
            check("no usage was ever known (cancelled before any usage chunk arrived), so nothing was deferred to the charge sink",
                  billing_context["charge_sink"].get("tokens", 0) == 0, billing_context)
        finally:
            server.qwen_async_client = saved

    asyncio.run(body())


def test_stream_deepseek_cancelled_mid_stream_propagates_and_exits_the_context_manager():
    print("\n# _stream_deepseek: a disconnect-shaped cancellation mid-stream propagates out, and __aexit__ ran")

    async def body():
        saved = server.deepseek_async_client
        manager = HangingDeepSeekManager("partial answer")
        server.deepseek_async_client = FakeDeepSeekClient(manager)
        try:
            billing_context = {"bill": True, "charge_sink": {}}
            agen = server._stream_deepseek("sys", [{"role": "user", "content": "q"}], "u1", "1.2.3.4", False, "/chat", billing_context=billing_context)
            task, chunks = await _run_until_first_chunk_then_cancel(agen)
            check("the first (and only) chunk was the partial answer text", chunks == ["partial answer"], chunks)
            check("the task really ended in CancelledError, not a normal return", task.cancelled())
            check("the fake DeepSeek stream manager's __aexit__ ran (async with's own language guarantee)", manager.aexited)
            check("get_final_message() was never reached (cancelled inside the text_stream loop, before the finally block's own await)",
                  billing_context["charge_sink"].get("tokens", 0) == 0, billing_context)
        finally:
            server.deepseek_async_client = saved

    asyncio.run(body())


def test_stream_gemini_media_cancelled_mid_stream_propagates_and_closes_the_underlying_stream():
    print("\n# _stream_gemini_media: a disconnect-shaped cancellation mid-stream propagates out, and the fake stream's cleanup ran")

    async def body():
        saved = server.gemini_client
        hanging = HangingGeminiChunkStream("partial answer")
        server.gemini_client = _patch_gemini_for_media(hanging)
        try:
            agen = server._stream_gemini_media(["doubt"], "image", [], "sys", "q", "u1", "1.2.3.4")
            task, chunks = await _run_until_first_chunk_then_cancel(agen)
            check("the first (and only) chunk was the partial answer text", chunks == ["partial answer"], chunks)
            check("the task really ended in CancelledError, not a normal return", task.cancelled())
            check("the fake Gemini stream's own cleanup (finally: self.aclosed = True) ran", hanging.aclosed)
        finally:
            server.gemini_client = saved

    asyncio.run(body())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_stream_qwen_cancelled_mid_stream_propagates_and_closes_the_underlying_stream()
    test_stream_deepseek_cancelled_mid_stream_propagates_and_exits_the_context_manager()
    test_stream_gemini_media_cancelled_mid_stream_propagates_and_closes_the_underlying_stream()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
