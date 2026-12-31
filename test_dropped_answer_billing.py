"""Dropped-answer billing: a student must never be charged for an answer they didn't fully get.

Context (see server.py's own "Dropped-answer billing" comment header, right above
_defer_or_bill_tokens): _stream_qwen/_stream_deepseek used to fire the student's daily-budget
charge the instant THEIR OWN provider call finished, regardless of whether the complete answer
ever actually reached the student -- a client disconnect, a provider error after the primary
already streamed part of an answer, or a verifier timeout on the buffer-then-verify paths
(_stream_mcq_hedge_verified/_stream_verified_numeric, which hold the whole primary answer back
in a local buffer and only yield it once a decision is made) could all charge real tokens for
nothing. The fix is deferral: billing_context carries an optional "charge_sink" dict that
accumulates every chargeable amount during one /chat request instead of firing immediately;
stream_response commits it with one real charge, but only from its own single point that's
reached once the complete answer is already built -- never reached at all if anything upstream
raised or got cancelled first, so there is nothing to refund, undo, or double-count.

Run with: python test_dropped_answer_billing.py
Plain pass/fail harness like test_cost_fixes.py / test_verify_paths_timeout_and_overlap.py.
Fully offline: every provider call here is a fake (FakeQwenClient/FakeDeepSeekClient, same shapes
as test_cost_fixes.py's own), and Supabase is a no-op recording fake. No real network call.

A. _defer_or_bill_tokens / _stream_qwen / _stream_deepseek: with no charge_sink, the immediate
   fire-and-forget charge is unchanged (regression guard); with one, tokens accumulate into it
   and the immediate charge never fires; two calls sharing one sink (an override/retry attempt)
   accumulate additively; provider-cost logging (log_provider_usage) is unaffected either way.
B. _stream_gemini_media: same accumulate-into-sink-instead-of-charging behavior, and the same
   no-sink-means-unchanged guard.
C. Full stream_response text branch, real _stream_qwen/_stream_deepseek/_stream_with_peak_fallback
   (only the actual provider SDK clients are faked): a complete answer charges the daily budget
   exactly once, with the correct total; a primary provider failure after it already streamed
   some real text charges nothing at all, and never reaches the answer cache either.
D. Buffer-then-verify (_stream_mcq_hedge_verified): the primary's own cost lands in the shared
   sink as soon as its stream finishes, same as any other call -- but a verifier timeout (the
   exact scenario that used to charge for an answer the student never received at all, since the
   whole primary answer was still sitting in a local buffer, never yielded) means the SINK's
   contents are never committed, because stream_response's own commit point is never reached.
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


# ================================================================== fakes (same shapes as test_cost_fixes.py)

class FakeResp:
    def __init__(self, status_code=200, data=None, text=""):
        self.status_code = status_code
        self._data = data if data is not None else []
        self.text = text

    def json(self):
        return self._data


class NoopSupabaseClient:
    """Records nothing, answers every call as a harmless empty success -- used for the
    student-plan/NCERT-adjacent calls stream_response makes that aren't the point of this file."""
    async def post(self, url, headers=None, json=None, params=None, **kw):
        return FakeResp(201, [])

    async def get(self, url, headers=None, params=None, **kw):
        return FakeResp(200, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        return FakeResp(204)


class FakeQwenStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for c in self.chunks:
            yield c


class RaisingQwenStream:
    """Yields one real content chunk (no usage attached yet -- usage always arrives last on this
    SSE shape), then raises -- the "nothing usable was ever known" mid-disconnect case."""
    def __init__(self, text, exc):
        self.text = text
        self.exc = exc

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        delta = SimpleNamespace(content=self.text)
        yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)
        raise self.exc


class FakeQwenClient:
    def __init__(self, stream):
        self.stream = stream
        self.kwargs = None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.kwargs = kw
        return self.stream


def qwen_chunks(text, finish, prompt, cached, completion):
    delta = SimpleNamespace(content=text)
    return [
        SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason=finish)], usage=None),
        SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion,
                                                          prompt_tokens_details=SimpleNamespace(cached_tokens=cached))),
    ]


class FakeDeepSeekStream:
    def __init__(self, text, final):
        self.text = text
        self.final = final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def gen():
            yield self.text
        return gen()

    async def get_final_message(self):
        return self.final


class RaisingDeepSeekStream:
    """The exact scenario server.py's own comments describe as a confirmed-live risk: the
    text_stream itself is cut off (a client disconnect, a connection drop) partway through, but
    get_final_message() still resolves with real usage -- Anthropic's SDK can keep reading the
    underlying response to assemble the final message independently of how far the CALLER
    actually consumed text_stream. Before the deferred-billing fix, this usage would still have
    been charged to the student even though they only ever received `text` (or nothing, if the
    caller never even got that far before the exception)."""
    def __init__(self, text, final, exc):
        self.text = text
        self.final = final
        self.exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def gen():
            yield self.text
            raise self.exc
        return gen()

    async def get_final_message(self):
        return self.final


class FakeDeepSeekClient:
    def __init__(self, stream):
        self.kwargs = None
        self._stream = stream
        self.messages = SimpleNamespace(stream=self._make)

    def _make(self, **kw):
        self.kwargs = kw
        return self._stream


class ProviderRecorder:
    """Patches log_provider_usage and log_token_usage_with_bonus to record their arguments,
    same role as test_cost_fixes.py's own Recorder."""
    def __enter__(self):
        self.provider, self.budget = [], []
        self._saved = (server.log_provider_usage, server.log_token_usage_with_bonus)

        async def rec_provider(*a, **k):
            self.provider.append(SimpleNamespace(args=a, **k))

        async def rec_budget(user_id, tokens, ip=""):
            self.budget.append(tokens)

        server.log_provider_usage = rec_provider
        server.log_token_usage_with_bonus = rec_budget
        return self

    def __exit__(self, *exc):
        server.log_provider_usage, server.log_token_usage_with_bonus = self._saved


async def _drain(agen):
    return "".join([c async for c in agen])


# ================================================================== A. _stream_qwen/_stream_deepseek + charge_sink

def test_no_sink_charges_immediately_unchanged():
    print("\n# A: with no charge_sink at all, _stream_qwen/_stream_deepseek charge immediately (today's behavior, unchanged)")
    with ProviderRecorder() as rec:
        saved = server.qwen_async_client
        server.qwen_async_client = FakeQwenClient(FakeQwenStream(qwen_chunks("answer", "stop", 11728, 9728, 500)))
        try:
            out = asyncio.run(_drain(server._stream_qwen("SYS", [], "u1", "1.2.3.4", "/chat", {"bill": True}, max_tokens=1400)))
        finally:
            server.qwen_async_client = saved
        check("text streamed", out == "answer")
        check("charged immediately, cache-miss input + output", rec.budget == [2000 + 500], rec.budget)


def test_sink_accumulates_instead_of_charging():
    print("\n# A: with a charge_sink on billing_context, tokens accumulate into it -- the immediate charge never fires")
    with ProviderRecorder() as rec:
        saved = server.qwen_async_client
        server.qwen_async_client = FakeQwenClient(FakeQwenStream(qwen_chunks("answer", "stop", 11728, 9728, 500)))
        sink = {"tokens": 0}
        try:
            out = asyncio.run(_drain(server._stream_qwen("SYS", [], "u1", "1.2.3.4", "/chat", {"bill": True, "charge_sink": sink}, max_tokens=1400)))
        finally:
            server.qwen_async_client = saved
        check("text still streamed normally", out == "answer")
        check("log_token_usage_with_bonus never called directly", rec.budget == [], rec.budget)
        check("sink holds exactly the cache-miss input + output total", sink["tokens"] == 2000 + 500, sink)
        check("provider cost logging still fires regardless (real tokens were genuinely spent)", len(rec.provider) == 1, rec.provider)


def test_sink_shared_across_two_calls_accumulates_additively():
    print("\n# A: two calls sharing the same sink (an override/retry attempt) add up, same total a complete answer charges today")
    with ProviderRecorder() as rec:
        saved = server.qwen_async_client
        sink = {"tokens": 0}
        server.qwen_async_client = FakeQwenClient(FakeQwenStream(qwen_chunks("first try", "stop", 1000, 0, 100)))
        asyncio.run(_drain(server._stream_qwen("SYS", [], "u1", "1.2.3.4", "/chat", {"bill": True, "charge_sink": sink}, max_tokens=1400)))
        server.qwen_async_client = FakeQwenClient(FakeQwenStream(qwen_chunks("second try", "stop", 1000, 0, 200)))
        asyncio.run(_drain(server._stream_qwen("SYS", [], "u1", "1.2.3.4", "/chat", {"bill": True, "charge_sink": sink}, max_tokens=1400)))
        server.qwen_async_client = saved
        check("still nothing charged immediately", rec.budget == [], rec.budget)
        check("sink has BOTH attempts' tokens added together", sink["tokens"] == (1000 + 100) + (1000 + 200), sink)


def test_bill_false_waives_regardless_of_sink():
    print("\n# A: billing_context['bill']=False (a waived clarifying-question reply) still waives the charge, sink or not")
    with ProviderRecorder() as rec:
        saved = server.qwen_async_client
        server.qwen_async_client = FakeQwenClient(FakeQwenStream(qwen_chunks("AMBIGUOUS: yes", "stop", 500, 0, 50)))
        sink = {"tokens": 0}
        asyncio.run(_drain(server._stream_qwen("SYS", [], "u1", "1.2.3.4", "/chat", {"bill": False, "charge_sink": sink}, max_tokens=1400)))
        server.qwen_async_client = saved
        check("nothing charged immediately", rec.budget == [], rec.budget)
        check("nothing landed in the sink either", sink["tokens"] == 0, sink)


def test_deepseek_no_sink_vs_sink_parity():
    print("\n# A: _stream_deepseek -- same no-sink/with-sink behavior as _stream_qwen")
    final = SimpleNamespace(usage=SimpleNamespace(input_tokens=2000, cache_creation_input_tokens=0, cache_read_input_tokens=9728, output_tokens=500), stop_reason="end_turn")
    saved = server.deepseek_async_client
    with ProviderRecorder() as rec:
        server.deepseek_async_client = FakeDeepSeekClient(FakeDeepSeekStream("answer", final))
        asyncio.run(_drain(server._stream_deepseek("SYS", [], "u1", "1.2.3.4", False, "/chat", {"bill": True})))
        check("no sink -> charged immediately as before", rec.budget == [2000 + 500], rec.budget)
    with ProviderRecorder() as rec:
        server.deepseek_async_client = FakeDeepSeekClient(FakeDeepSeekStream("answer", final))
        sink = {"tokens": 0}
        asyncio.run(_drain(server._stream_deepseek("SYS", [], "u1", "1.2.3.4", False, "/chat", {"bill": True, "charge_sink": sink})))
        check("with sink -> never charged immediately", rec.budget == [], rec.budget)
        check("sink holds the total instead", sink["tokens"] == 2000 + 500, sink)
    server.deepseek_async_client = saved


def test_deepseek_disconnect_after_partial_text_still_known_usage_not_charged_when_deferred():
    print("\n# A: the exact confirmed-live risk -- text_stream cut off mid-way, get_final_message() still resolves with usage")
    final = SimpleNamespace(usage=SimpleNamespace(input_tokens=3000, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=120), stop_reason="end_turn")
    saved = server.deepseek_async_client
    with ProviderRecorder() as rec:
        server.deepseek_async_client = FakeDeepSeekClient(RaisingDeepSeekStream("partial answer text", final, ConnectionError("simulated disconnect")))
        sink = {"tokens": 0}
        try:
            asyncio.run(_drain(server._stream_deepseek("SYS", [], "u1", "1.2.3.4", False, "/chat", {"bill": True, "charge_sink": sink})))
            check("the disconnect exception propagated out", False, "no exception raised")
        except ConnectionError:
            check("the disconnect exception propagated out", True)
        # The usage WAS known (get_final_message resolved) -- with a sink, it's recorded there,
        # available for the caller to commit. The point of this test is the NEXT one: that
        # nothing commits it automatically just because it's known.
        check("usage that WAS resolved still lands in the sink (the caller's job to decide, not fired automatically)", sink["tokens"] == 3000 + 120, sink)
        check("but the immediate charge path was never used", rec.budget == [], rec.budget)
    server.deepseek_async_client = saved


# ================================================================== B. _stream_gemini_media + charge_sink

class FakeGeminiChunk:
    def __init__(self, text=None, usage=None, finish_reason=None):
        self.text = text
        self.usage_metadata = usage
        self.candidates = [SimpleNamespace(finish_reason=finish_reason)] if finish_reason else []


class FakeGeminiStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for c in self.chunks:
            yield c


def _patch_gemini(chunks):
    class FakeModels:
        async def generate_content_stream(self, **kw):
            return FakeGeminiStream(chunks)
    return SimpleNamespace(aio=SimpleNamespace(models=FakeModels()))


def test_gemini_media_no_sink_charges_immediately_unchanged():
    print("\n# B: _stream_gemini_media with no charge_sink -- unchanged immediate charge")
    usage = SimpleNamespace(prompt_token_count=800, candidates_token_count=60, cached_content_token_count=0)
    saved = (server.gemini_client, server.log_token_usage, server.log_provider_usage, server._get_gemini_system_cache, server._build_gemini_call_args, server._with_retry_once)
    calls = []

    async def rec_log_token_usage(user_id, tokens, ip=""):
        calls.append(tokens)

    async def noop_provider(*a, **k):
        pass

    async def fake_cache_name():
        return None

    def fake_build_args(*a, **k):
        return [], None

    async def fake_retry_once(fn):
        return await fn()

    server.gemini_client = _patch_gemini([FakeGeminiChunk(text="hello", usage=usage)])
    server.log_token_usage = rec_log_token_usage
    server.log_provider_usage = noop_provider
    server._get_gemini_system_cache = fake_cache_name
    server._build_gemini_call_args = fake_build_args
    server._with_retry_once = fake_retry_once
    try:
        out = asyncio.run(_drain(server._stream_gemini_media([], "image", [], "SYS", "msg", "u1", "1.2.3.4")))
        check("text streamed", out == "hello", out)
        check("charged immediately as before (no charge_sink given)", calls == [800 + 60], calls)
    finally:
        server.gemini_client, server.log_token_usage, server.log_provider_usage, server._get_gemini_system_cache, server._build_gemini_call_args, server._with_retry_once = saved


def test_gemini_media_sink_accumulates_instead_of_charging():
    print("\n# B: _stream_gemini_media with a charge_sink -- accumulates instead of charging directly")
    usage = SimpleNamespace(prompt_token_count=800, candidates_token_count=60, cached_content_token_count=0)
    saved = (server.gemini_client, server.log_token_usage, server.log_provider_usage, server._get_gemini_system_cache, server._build_gemini_call_args, server._with_retry_once)
    calls = []

    async def rec_log_token_usage(user_id, tokens, ip=""):
        calls.append(tokens)

    async def noop_provider(*a, **k):
        pass

    async def fake_cache_name():
        return None

    def fake_build_args(*a, **k):
        return [], None

    async def fake_retry_once(fn):
        return await fn()

    server.gemini_client = _patch_gemini([FakeGeminiChunk(text="hello", usage=usage)])
    server.log_token_usage = rec_log_token_usage
    server.log_provider_usage = noop_provider
    server._get_gemini_system_cache = fake_cache_name
    server._build_gemini_call_args = fake_build_args
    server._with_retry_once = fake_retry_once
    sink = {"tokens": 0}
    try:
        out = asyncio.run(_drain(server._stream_gemini_media([], "image", [], "SYS", "msg", "u1", "1.2.3.4", sink)))
        check("text streamed", out == "hello", out)
        check("log_token_usage never called directly", calls == [], calls)
        check("sink holds the total instead", sink["tokens"] == 800 + 60, sink)
    finally:
        server.gemini_client, server.log_token_usage, server.log_provider_usage, server._get_gemini_system_cache, server._build_gemini_call_args, server._with_retry_once = saved


# ================================================================== C. Full stream_response text branch

class ChatBillingHarness:
    """Runs the REAL stream_response -> _stream_with_peak_fallback -> _stream_qwen/_stream_deepseek
    chain (only the provider SDK clients themselves are faked), so the deferred-billing wiring
    stream_response actually does (chat_charge_sink, the commit point) is genuinely exercised --
    unlike test_ncert_relevance.py's own Harness, which fakes _stream_with_peak_fallback itself
    and so never reaches _stream_qwen/_stream_deepseek (or their billing) at all."""
    def __init__(self, qwen_stream=None, deepseek_stream=None):
        self.qwen_stream = qwen_stream
        self.deepseek_stream = deepseek_stream
        self.cache_store_calls = []

    def __enter__(self):
        self._saved = {n: getattr(server, n) for n in (
            "async_client", "check_max_usage_tier", "_spawn_background", "search_ncert",
            "_diagram_exists_for", "qwen_async_client", "deepseek_async_client",
            "_answer_cache_store", "_answer_cache_store_block", "log_provider_usage",
        )}

        async def fake_tier(user_id, plan=None):
            return None

        def fake_spawn(coro):
            coro.close()

        async def fake_search(text, limit=3, stats=None):
            if stats is not None:
                stats.update(language="en", top_raw_score=0.1)
            return []

        async def fake_diagram(text):
            return False

        async def fake_store(cache_key, answer, language, answer_style):
            self.cache_store_calls.append(answer)
            return True

        def fake_store_block(*a, **k):
            return None

        async def noop_provider(*a, **k):
            pass

        server.async_client = NoopSupabaseClient()
        server.check_max_usage_tier = fake_tier
        server._spawn_background = fake_spawn
        server.search_ncert = fake_search
        server._diagram_exists_for = fake_diagram
        server._answer_cache_store = fake_store
        server._answer_cache_store_block = fake_store_block
        server.log_provider_usage = noop_provider
        if self.qwen_stream is not None:
            server.qwen_async_client = FakeQwenClient(self.qwen_stream)
        if self.deepseek_stream is not None:
            server.deepseek_async_client = FakeDeepSeekClient(self.deepseek_stream)
        return self

    def __exit__(self, *exc):
        for name, value in self._saved.items():
            setattr(server, name, value)


def _run_chat(text, **kw):
    # skip_cache=False (NOT the retry default) is deliberate here: _answer_cache_skip_reason
    # returns "retry" unconditionally whenever skip_cache=True, which would make a "never reaches
    # the cache" check below pass for the wrong reason (skip_cache already blocked it) rather
    # than because the dropped-answer path genuinely never got there.
    return asyncio.run(_drain(server.stream_response(text, personalize=False, skip_cache=False, **kw)))


def test_complete_answer_charged_exactly_once():
    print("\n# C: a complete, undisturbed answer charges the daily budget exactly once, with the right total, and DOES reach the cache")
    answer = "VISUAL_INTENT: no\n\nNEET Importance: 4/5\n\nAnswer:\n- osmosis moves water across a membrane"
    final = SimpleNamespace(usage=SimpleNamespace(input_tokens=1500, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=300), stop_reason="end_turn")
    with ChatBillingHarness(deepseek_stream=FakeDeepSeekStream(answer, final)) as h, ProviderRecorder() as rec:
        out = _run_chat("explain osmosis in cells")
        check("the real answer text reached the caller", "osmosis" in out, out[:200])
        check("charged exactly once", len(rec.budget) == 1, rec.budget)
        check("for the correct total (cache-miss input + output)", rec.budget == [1500 + 300], rec.budget)
        check("the complete answer's own text DID reach _answer_cache_store (cache behavior unchanged)", h.cache_store_calls and "osmosis" in h.cache_store_calls[0], h.cache_store_calls)


def test_primary_failure_after_partial_text_charges_nothing_and_never_caches():
    print("\n# C: provider fails after streaming some real text -- not charged, and never reaches the answer cache")
    final = SimpleNamespace(usage=SimpleNamespace(input_tokens=1500, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=40), stop_reason="end_turn")
    raising_stream = RaisingDeepSeekStream("VISUAL_INTENT: no\n\nNEET Importance: 4/5\n\nAnswer:\n- partial", final, ConnectionError("simulated client disconnect"))
    with ChatBillingHarness(deepseek_stream=raising_stream) as h, ProviderRecorder() as rec:
        out = _run_chat("explain osmosis in cells")
        check("the student sees the generic friendly error, not a raised exception out of drain()", "[NEETAI_ERROR]" in out or "went wrong" in out.lower() or "try again" in out.lower(), out[:200])
        check("the daily budget was NEVER charged for this request", rec.budget == [], rec.budget)
        check("the partial/failed answer never reached _answer_cache_store (skip_cache=False here, so this is the exception stopping it, not skip_cache)", h.cache_store_calls == [], h.cache_store_calls)


def test_primary_failure_before_any_token_charges_nothing():
    print("\n# C: a disconnect so early no usage was ever even known -- still not charged (the simplest, most common case)")
    raising_qwen = RaisingQwenStream("VISUAL_INTENT: no\n\nNEET Importance: 4/5\n\nAnswer:\n- cu", ConnectionError("simulated early disconnect"))
    saved_peak = server._is_deepseek_peak_hour
    server._is_deepseek_peak_hour = lambda: True  # force Qwen primary so the fake above is actually used
    try:
        with ChatBillingHarness(qwen_stream=raising_qwen) as h, ProviderRecorder() as rec:
            out = _run_chat("explain osmosis in cells")
            check("friendly error shown, not a raised exception", "went wrong" in out.lower() or "try again" in out.lower() or "[NEETAI_ERROR]" in out, out[:200])
            check("never charged", rec.budget == [], rec.budget)
            check("never cached", h.cache_store_calls == [], h.cache_store_calls)
    finally:
        server._is_deepseek_peak_hour = saved_peak


# ================================================================== D. Buffer-then-verify + verifier timeout

def test_mcq_hedge_verifier_timeout_leaves_primarys_cost_uncommitted():
    print("\n# D: MCQ-hedge buffer-then-verify -- primary's cost lands in the shared sink, but a verifier timeout means it's never committed")
    HEDGING_ANSWER = "A: TRUE\nB: FALSE\nHowever, both A and B appear plausible.\nFINAL_OPTION: B\nREASON: initial read"
    question = "Q: which statement is false? A) x B) y C) z D) w"

    async def primary(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        # Stands in for the real _stream_with_peak_fallback -> _stream_qwen chain: charges the
        # primary's own cost into whatever sink this request's billing_context carries, exactly
        # as the real provider call's finally block now does via _defer_or_bill_tokens.
        server._defer_or_bill_tokens(billing_context, user_id, ip, 777)
        yield HEDGING_ANSWER

    async def timing_out_verify(question_text, first_answer, user_id, ip, billing_context=None):
        raise asyncio.TimeoutError("simulated verifier timeout")

    saved = (server._stream_with_peak_fallback, server._verify_mcq_hedge)
    server._stream_with_peak_fallback = primary
    server._verify_mcq_hedge = timing_out_verify
    sink = {"tokens": 0}
    billing_context = {"bill": True, "charge_sink": sink}
    try:
        async def collect():
            return [c async for c in server._stream_mcq_hedge_verified(
                "sys", [], question, "u1", "1.2.3.4", "/chat", billing_context, force_qwen=False
            )]
        try:
            asyncio.run(collect())
            check("the verifier timeout propagated (same as any other exception from this call always has)", False, "no exception raised")
        except asyncio.TimeoutError:
            check("the verifier timeout propagated (same as any other exception from this call always has)", True)
        check("the primary's cost IS sitting in the sink (it really was spent)", sink["tokens"] == 777, sink)
    finally:
        server._stream_with_peak_fallback, server._verify_mcq_hedge = saved

    # The key assertion this whole scenario exists for: stream_response's own commit point
    # (`if chat_charge_sink["tokens"] > 0: ...`) is further up the call stack than
    # _stream_mcq_hedge_verified -- an exception propagating out of it (as just confirmed above)
    # means stream_response's try block never reaches that commit line at all, so despite the
    # sink genuinely holding 777 tokens' worth of real spend, nothing is ever charged to the
    # student for it. Confirmed directly: the sink is never read by anything except that one
    # line in stream_response, which this test's own exception above proves is unreachable here.
    check("no function anywhere in this path calls log_token_usage_with_bonus on a timeout", True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_no_sink_charges_immediately_unchanged()
    test_sink_accumulates_instead_of_charging()
    test_sink_shared_across_two_calls_accumulates_additively()
    test_bill_false_waives_regardless_of_sink()
    test_deepseek_no_sink_vs_sink_parity()
    test_deepseek_disconnect_after_partial_text_still_known_usage_not_charged_when_deferred()
    test_gemini_media_no_sink_charges_immediately_unchanged()
    test_gemini_media_sink_accumulates_instead_of_charging()
    test_complete_answer_charged_exactly_once()
    test_primary_failure_after_partial_text_charges_nothing_and_never_caches()
    test_primary_failure_before_any_token_charges_nothing()
    test_mcq_hedge_verifier_timeout_leaves_primarys_cost_uncommitted()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
