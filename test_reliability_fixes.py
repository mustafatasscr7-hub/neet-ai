"""Focused regression tests for the 2026-12-23 reliability-audit fixes in server.py.

Run with: python test_reliability_fixes.py
Plain pass/fail harness like test_cost_fixes.py. Fully offline: every provider/Supabase call is
a fake. Nothing here waits for a real 15s/120s/10s/5s production timeout to fire -- each guard
is exercised either by an immediate failure (the same code path a real timeout eventually takes)
or by calling the same helper with an explicitly short override, except the one startup-warm-up
test that genuinely waits out its real 5s cap.

A1: Hindi NCERT Gemini embedding -- a failing embed_content call returns None instead of raising,
    and _match_with_merge_fallback treats a failed embed the same as a failed search (empty
    result), never calling search_fn with it.
A2: Image/PDF Gemini stream -- a stream that never starts, or starts then stalls, ends in a
    clean TimeoutError instead of hanging forever.
A3: NCERT retrieval failing inside the main /chat gather falls back to "nothing retrieved"
    instead of crashing the whole answer.
A4: The lifespan() OpenAI warm-up call never raises, even when the provider hangs or fails.
A5: /title and /summarize-answer fall back to their existing default instead of raising when
    DeepSeek fails.
C7: Referral credit claims the row atomically first (never credits twice on a lost race), and
    reverts + alerts on a partial credit failure instead of marking it "completed" regardless.
C8: /merge-guest-usage claims (zeroes) the guest row before crediting the account, instead of
    crediting first and risking a double-count on a later retry.
C9: A lost decrement_bonus_tokens response is now logged + sent to Sentry, not silently
    swallowed (behavior -- charging the full amount -- is unchanged).
D10: embedding_cache read ignores a non-200 body instead of treating it as a cache hit.
D11: /personalised-test-questions skips a failed per-subject fetch instead of leaking its error
     body into the question pool.
D12: log_provider_usage failures reach Sentry (rate-limited to once/minute/process), not just
     silence.
"""
import asyncio
import os
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server
from test_cost_fixes import fake_request
from test_ncert_relevance import Harness, drain, ANSWER_WITH_CITATION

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
    """Same pytest-visibility gap as test_answer_quality_fixes.py/test_no_service_key_bearer.py --
    without this, pytest reports every test_* function here as PASSED regardless of what
    check() recorded, since none of them use a bare assert."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


class FakeResp:
    def __init__(self, status_code=200, data=None, text=""):
        self.status_code = status_code
        self._data = data if data is not None else []
        self.text = text

    def json(self):
        return self._data


async def _collect(agen):
    return [c async for c in agen]


# ---------------------------------------------------------------- A1

def test_gemini_embedding_failure_falls_back_to_none():
    print("\n# A1: a failing Gemini embed_content call returns None, never raises")
    saved = server.gemini_client

    class RaisingModels:
        @staticmethod
        def embed_content(model, contents):
            raise RuntimeError("simulated Gemini outage")

    class RaisingGemini:
        models = RaisingModels

    server.gemini_client = RaisingGemini
    try:
        result = asyncio.run(server._get_gemini_query_embedding("what is photosynthesis"))
        check("failed embed returns None, not an exception", result is None)
    finally:
        server.gemini_client = saved


def test_gemini_embedding_success_still_works_offloaded():
    print("\n# A1: a successful embed still returns the real vector (now run via asyncio.to_thread)")
    saved = server.gemini_client

    class WorkingModels:
        @staticmethod
        def embed_content(model, contents):
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1, 0.2, 0.3])])

    class WorkingGemini:
        models = WorkingModels

    server.gemini_client = WorkingGemini
    try:
        result = asyncio.run(server._get_gemini_query_embedding("what is photosynthesis"))
        check("successful embed still returns the real vector", result == [0.1, 0.2, 0.3], result)
    finally:
        server.gemini_client = saved


def test_merge_fallback_treats_failed_embed_as_empty_result():
    print("\n# A1: _match_with_merge_fallback never crashes when embed_fn itself fails, and never searches with it")
    async def failing_embed(text):
        return None

    async def search_fn(embedding):
        raise AssertionError("search_fn must never be called with a failed embedding")

    result = asyncio.run(server._match_with_merge_fallback("some query", failing_embed, search_fn, 0.3))
    check("failed embed -> empty result, search never attempted", result == [])


# ---------------------------------------------------------------- A2

def test_stall_guard_allows_normal_stream_through_unchanged():
    print("\n# A2: a normal (non-stalling) stream passes through the stall guard unchanged")
    async def normal_stream():
        yield "a"
        yield "b"

    out = asyncio.run(_collect(server._stall_timeout_guard(normal_stream(), 5)))
    check("every chunk comes through unchanged", out == ["a", "b"], out)


def test_stall_guard_times_out_on_a_mid_stream_stall():
    print("\n# A2: a stream that stalls AFTER its first chunk still ends in a clean TimeoutError")
    async def stalling_stream():
        yield "first"
        await asyncio.sleep(10)
        yield "never"  # pragma: no cover -- never reached

    async def run():
        chunks = []
        try:
            async for c in server._stall_timeout_guard(stalling_stream(), 0.05):
                chunks.append(c)
            return chunks, False
        except TimeoutError:
            return chunks, True

    chunks, timed_out = asyncio.run(run())
    check("first chunk still delivered before the stall", chunks == ["first"], chunks)
    check("stall past the budget raises a clean TimeoutError", timed_out)


def test_stream_with_stream_timeout_guard_times_out_when_nothing_ever_arrives():
    print("\n# A2: a Gemini media stream that never starts also ends in a clean TimeoutError, not a hang")
    async def dead_stream():
        await asyncio.sleep(10)
        yield "never"  # pragma: no cover -- never reached

    async def run():
        try:
            async for _c in server._stream_with_stream_timeout_guard(dead_stream(), timeout=0.05):
                pass
            return False
        except TimeoutError:
            return True

    check("dead stream raises TimeoutError instead of hanging forever", asyncio.run(run()))


# ---------------------------------------------------------------- A3

def test_ncert_gather_failure_falls_back_to_empty_retrieval():
    print("\n# A3: NCERT retrieval raising (e.g. an OpenAI embedding outage) must not crash /chat -- the answer still streams")
    async def raising_search(text, limit=3, stats=None):
        raise RuntimeError("simulated OpenAI embedding outage")

    with Harness(ANSWER_WITH_CITATION, []) as h:
        server.search_ncert = raising_search
        out = asyncio.run(drain(server.stream_response("What is the SI unit of force?", personalize=False, skip_cache=True)))
    check("answer still streamed despite NCERT retrieval failing", "Answer" in out, out[:300])
    check("no raw exception text leaked to the student", "RuntimeError" not in out and "Traceback" not in out, out[:300])


# ---------------------------------------------------------------- A4

def test_warmup_never_raises_on_immediate_failure():
    print("\n# A4: an immediately-failing OpenAI warm-up call never raises")
    saved = server.openai_async_client

    class FailingEmbeddings:
        @staticmethod
        async def create(model, input):
            raise RuntimeError("simulated OpenAI outage")

    class FailingClient:
        embeddings = FailingEmbeddings

    server.openai_async_client = FailingClient
    try:
        asyncio.run(server._warm_openai_embedding_connection("test"))
        check("warm-up never raises on a hard failure", True)
    finally:
        server.openai_async_client = saved


def test_warmup_honors_its_5s_cap_on_a_hang():
    print("\n# A4: a hanging OpenAI warm-up call gives up within its 5s cap instead of the SDK's own multi-minute default")
    saved = server.openai_async_client

    class HangingEmbeddings:
        @staticmethod
        async def create(model, input):
            await asyncio.sleep(10)

    class HangingClient:
        embeddings = HangingEmbeddings

    server.openai_async_client = HangingClient
    try:
        t0 = time.monotonic()
        asyncio.run(server._warm_openai_embedding_connection("test"))
        elapsed = time.monotonic() - t0
        check("warm-up gives up well before the real 10s hang (honoring its 5s cap)", elapsed < 8, f"elapsed={elapsed:.2f}s")
    finally:
        server.openai_async_client = saved


# ---------------------------------------------------------------- A5

class _FailingDeepSeekClient:
    class messages:
        @staticmethod
        async def create(**kw):
            raise RuntimeError("simulated DeepSeek outage")


def test_title_falls_back_on_provider_failure():
    print("\n# A5: /title falls back to its existing default instead of raising when DeepSeek fails")
    saved = (server.deepseek_async_client, server.enforce_daily_budget)
    server.deepseek_async_client = _FailingDeepSeekClient
    async def noop(*a, **k):
        return None
    server.enforce_daily_budget = noop
    try:
        out = asyncio.run(server.generate_title(server.Message(text="explain osmosis"), fake_request(), None, "u1"))
        check("/title falls back to 'Casual Chat' instead of 500ing", out == {"title": "Casual Chat"}, out)
    finally:
        server.deepseek_async_client, server.enforce_daily_budget = saved


def test_summarize_answer_falls_back_on_provider_failure():
    print("\n# A5: /summarize-answer falls back to an empty summary instead of raising when DeepSeek fails")
    saved = (server.deepseek_async_client, server.enforce_daily_budget)
    server.deepseek_async_client = _FailingDeepSeekClient
    async def noop(*a, **k):
        return None
    server.enforce_daily_budget = noop
    try:
        out = asyncio.run(server.summarize_answer(server.SummarizeAnswerRequest(text="long answer"), fake_request(), None, "u1"))
        check("/summarize-answer falls back to an empty summary instead of 500ing", out == {"summary": ""}, out)
    finally:
        server.deepseek_async_client, server.enforce_daily_budget = saved


# ---------------------------------------------------------------- C7

class ReferralFakeClient:
    def __init__(self, referral_row, claim_succeeds=True, credit_statuses=(200, 200)):
        self.referral_row = referral_row
        self.claim_succeeds = claim_succeeds
        self.credit_statuses = list(credit_statuses)
        self.patches = []
        self.posts = []

    async def get(self, url, headers=None, params=None, **kw):
        if "/referrals" in url:
            return FakeResp(200, [self.referral_row] if self.referral_row else [])
        return FakeResp(200, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        self.patches.append(SimpleNamespace(params=params or {}, json=json))
        if json.get("status") == "completed":
            if self.claim_succeeds:
                return FakeResp(200, [dict(self.referral_row, **json)])
            return FakeResp(200, [])  # lost the race -- another call already claimed it
        return FakeResp(200, [dict(self.referral_row, **json)] if self.referral_row else [])

    async def post(self, url, headers=None, json=None, **kw):
        self.posts.append(SimpleNamespace(json=json))
        status = self.credit_statuses.pop(0) if self.credit_statuses else 200
        return FakeResp(status)


def test_referral_claim_lost_race_never_credits():
    print("\n# C7: losing the atomic claim (already handled by a concurrent call) never credits anyone")
    referral = {"id": "r1", "referrer_id": "ref1", "referred_id": "stu1", "status": "pending"}
    fake = ReferralFakeClient(referral, claim_succeeds=False)
    saved = server.async_client
    server.async_client = fake
    try:
        result = asyncio.run(server._try_credit_referral_reward("stu1"))
        check("lost claim race -> returns None", result is None, result)
        check("lost claim race -> no bonus RPC ever called", len(fake.posts) == 0, fake.posts)
    finally:
        server.async_client = saved


def test_referral_credit_happy_path():
    print("\n# C7: a clean claim + two successful credits returns the reward dict")
    referral = {"id": "r1", "referrer_id": "ref1", "referred_id": "stu1", "status": "pending"}
    fake = ReferralFakeClient(referral, claim_succeeds=True, credit_statuses=(200, 200))
    saved = server.async_client
    server.async_client = fake
    try:
        result = asyncio.run(server._try_credit_referral_reward("stu1"))
        check("happy path returns the reward dict", result == {"referrer_id": "ref1", "referred_id": "stu1", "bonus_each": server.REFERRAL_BONUS_TOKENS}, result)
        check("both sides credited", len(fake.posts) == 2, fake.posts)
    finally:
        server.async_client = saved


def test_referral_partial_credit_failure_reverts_to_pending():
    print("\n# C7: one credit failing reverts the referral to pending instead of leaving it falsely 'completed'")
    referral = {"id": "r1", "referrer_id": "ref1", "referred_id": "stu1", "status": "pending"}
    fake = ReferralFakeClient(referral, claim_succeeds=True, credit_statuses=(200, 500))
    saved = (server.async_client, server.sentry_sdk.capture_exception)
    captured = []
    server.async_client = fake
    server.sentry_sdk.capture_exception = lambda e: captured.append(e)
    try:
        result = asyncio.run(server._try_credit_referral_reward("stu1"))
        check("partial credit failure -> returns None, not falsely successful", result is None, result)
        reverts = [p for p in fake.patches if p.json.get("status") == "pending"]
        check("referral reverted back to pending", len(reverts) == 1, fake.patches)
        check("the partial failure was sent to Sentry", len(captured) == 1, captured)
    finally:
        server.async_client, server.sentry_sdk.capture_exception = saved


# ---------------------------------------------------------------- C8

class MergeGuestFakeClient:
    def __init__(self, tokens_used, claim_succeeds=True):
        self.tokens_used = tokens_used
        self.claim_succeeds = claim_succeeds
        self.patches = []

    async def get(self, url, headers=None, params=None, **kw):
        return FakeResp(200, [{"tokens_used": self.tokens_used}] if self.tokens_used else [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        self.patches.append(SimpleNamespace(params=params or {}, json=json))
        return FakeResp(200, [{"tokens_used": 0}] if self.claim_succeeds else [])


def test_merge_guest_usage_claims_before_crediting():
    print("\n# C8: a successful claim (zeroing the row) is what gates crediting the account")
    fake = MergeGuestFakeClient(500, claim_succeeds=True)
    logged = []

    async def rec_log(user_id, tokens, ip=""):
        logged.append((user_id, tokens))

    saved = (server.async_client, server.log_token_usage)
    server.async_client, server.log_token_usage = fake, rec_log
    try:
        out = asyncio.run(server.merge_guest_usage(server.MergeGuestUsageRequest(user_id="u1"), fake_request(), "u1"))
        check("merged reports the claimed tokens", out == {"merged": 500}, out)
        check("account credited exactly once", logged == [("u1", 500)], logged)
        check("claim PATCH was conditioned on the exact tokens just read", fake.patches[0].params.get("tokens_used") == "eq.500", fake.patches[0].params)
    finally:
        server.async_client, server.log_token_usage = saved


def test_merge_guest_usage_skips_credit_when_claim_fails():
    print("\n# C8: losing the claim (already merged by a concurrent call) never double-credits")
    fake = MergeGuestFakeClient(500, claim_succeeds=False)
    logged = []

    async def rec_log(user_id, tokens, ip=""):
        logged.append((user_id, tokens))

    saved = (server.async_client, server.log_token_usage)
    server.async_client, server.log_token_usage = fake, rec_log
    try:
        out = asyncio.run(server.merge_guest_usage(server.MergeGuestUsageRequest(user_id="u1"), fake_request(), "u1"))
        check("lost claim -> reports nothing merged", out == {"merged": 0}, out)
        check("lost claim -> account never credited", logged == [], logged)
    finally:
        server.async_client, server.log_token_usage = saved


# ---------------------------------------------------------------- C9

def test_log_token_usage_with_bonus_alerts_on_lost_decrement_response():
    print("\n# C9: a lost decrement_bonus_tokens response is now visible instead of silently swallowed")
    class FailingClient:
        async def post(self, url, headers=None, json=None, **kw):
            raise RuntimeError("simulated network blip")

    logged = []

    async def rec_log_token_usage(user_id, tokens, ip=""):
        logged.append((user_id, tokens))

    captured = []
    saved = (server.async_client, server.log_token_usage, server.sentry_sdk.capture_message)
    server.async_client = FailingClient()
    server.log_token_usage = rec_log_token_usage
    server.sentry_sdk.capture_message = lambda msg, level="info": captured.append((msg, level))
    try:
        asyncio.run(server.log_token_usage_with_bonus("u1", 100, "1.2.3.4"))
        check("behavior unchanged: still charges the full amount to the daily budget", logged == [("u1", 100)], logged)
        check("the lost response is now sent to Sentry as a warning", captured and captured[0][1] == "warning", captured)
    finally:
        server.async_client, server.log_token_usage, server.sentry_sdk.capture_message = saved


# ---------------------------------------------------------------- D10

def test_get_embedding_cache_read_failure_falls_through_to_fresh_embedding():
    print("\n# D10: a non-200 embedding_cache read is treated as a cache miss, not an error")
    class FakeCacheClient:
        async def get(self, url, headers=None, **kw):
            return FakeResp(500, text='{"message":"internal error"}')

        async def post(self, url, headers=None, json=None, **kw):
            return FakeResp(201)

    class FakeEmbeddings:
        @staticmethod
        async def create(model, input):
            return SimpleNamespace(data=[SimpleNamespace(embedding=[0.4, 0.5])])

    class FakeOpenAI:
        embeddings = FakeEmbeddings

    saved = (server.async_client, server.openai_async_client)
    server.async_client, server.openai_async_client = FakeCacheClient(), FakeOpenAI
    try:
        result = asyncio.run(server.get_embedding("some text"))
        check("falls through to a fresh embedding instead of crashing on the bad cache body", result == [0.4, 0.5], result)
    finally:
        server.async_client, server.openai_async_client = saved


# ---------------------------------------------------------------- D11

def test_sample_personalised_questions_skips_failed_subject():
    print("\n# D11: a failed per-subject PYQ fetch is skipped, never leaked into the question pool")
    class FakePyqClient:
        async def get(self, url, headers=None, params=None, **kw):
            if params.get("subject") == "eq.Physics":
                return FakeResp(500, data={"message": "internal error", "code": "500"}, text="error")
            # option_a..d non-blank: server.py's is_renderable_mcq (the broken-MCQ safety net)
            # would otherwise treat these minimal fixture rows as broken (all options blank) and
            # drop them from the pool, which isn't what this test is about.
            opts = {"option_a": "A", "option_b": "B", "option_c": "C", "option_d": "D"}
            return FakeResp(200, [{"id": "q1", "subject": "Biology", **opts}, {"id": "q2", "subject": "Biology", **opts}])

    saved = server.async_client
    server.async_client = FakePyqClient()
    try:
        selections = [SimpleNamespace(subject="Physics", chapters=[]), SimpleNamespace(subject="Biology", chapters=[])]
        selected, count, available = asyncio.run(server._sample_personalised_questions(selections, 5))
        check("the failed subject's error body never entered the pool", all(isinstance(q, dict) and "subject" in q for q in selected), selected)
        check("only the successful subject's real rows are available", available == 2, available)
    finally:
        server.async_client = saved


# ---------------------------------------------------------------- D12

def test_log_provider_usage_failure_reaches_sentry_rate_limited():
    print("\n# D12: a provider_usage_log failure now reaches Sentry, but only once per minute per process")
    class FailingClient:
        async def post(self, url, headers=None, json=None, **kw):
            raise RuntimeError("simulated Supabase outage")

    captured = []
    saved = (server.async_client, server.sentry_sdk.capture_exception, server._LOG_PROVIDER_USAGE_LAST_ALERT_AT)
    server.async_client = FailingClient()
    server.sentry_sdk.capture_exception = lambda e: captured.append(e)
    server._LOG_PROVIDER_USAGE_LAST_ALERT_AT = 0.0
    try:
        asyncio.run(server.log_provider_usage("deepseek-flash", False, 10, 5, 0.0, "/chat", "u1"))
        check("first failure reaches Sentry", len(captured) == 1, captured)
        asyncio.run(server.log_provider_usage("deepseek-flash", False, 10, 5, 0.0, "/chat", "u1"))
        check("a second failure within the same minute is suppressed", len(captured) == 1, captured)
    finally:
        server.async_client, server.sentry_sdk.capture_exception, server._LOG_PROVIDER_USAGE_LAST_ALERT_AT = saved


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_gemini_embedding_failure_falls_back_to_none()
    test_gemini_embedding_success_still_works_offloaded()
    test_merge_fallback_treats_failed_embed_as_empty_result()
    test_stall_guard_allows_normal_stream_through_unchanged()
    test_stall_guard_times_out_on_a_mid_stream_stall()
    test_stream_with_stream_timeout_guard_times_out_when_nothing_ever_arrives()
    test_ncert_gather_failure_falls_back_to_empty_retrieval()
    test_warmup_never_raises_on_immediate_failure()
    test_warmup_honors_its_5s_cap_on_a_hang()
    test_title_falls_back_on_provider_failure()
    test_summarize_answer_falls_back_on_provider_failure()
    test_referral_claim_lost_race_never_credits()
    test_referral_credit_happy_path()
    test_referral_partial_credit_failure_reverts_to_pending()
    test_merge_guest_usage_claims_before_crediting()
    test_merge_guest_usage_skips_credit_when_claim_fails()
    test_log_token_usage_with_bonus_alerts_on_lost_decrement_response()
    test_get_embedding_cache_read_failure_falls_through_to_fresh_embedding()
    test_sample_personalised_questions_skips_failed_subject()
    test_log_provider_usage_failure_reaches_sentry_rate_limited()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
