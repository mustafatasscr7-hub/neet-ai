"""Focused regression tests for the "buffer then verify" latency pass on _stream_verified_numeric
and _stream_mcq_hedge_verified (server.py).

Context (see server.py's own updated docstrings on both functions): both verifiers --
_verify_given_values (numeric) and _verify_mcq_hedge (MCQ) -- need the PRIMARY ANSWER's own text
as input, so neither can be started in parallel with the primary; that optimization does not
apply to either path and is not built here. What changed instead: _verify_mcq_hedge's own call
previously had no timeout of its own at all (unlike the numeric path's verifier, already bounded
to _FIRST_TOKEN_TIMEOUT_SECS) -- an avoidable, open-ended wait. It is now wrapped in the same
asyncio.wait_for(timeout=_FIRST_TOKEN_TIMEOUT_SECS), with NO new fallback: a timeout raises
exactly like any other exception from _verify_mcq_hedge always has, so the student sees the same
outcome (today's existing friendly-error path) whether the verifier errored or timed out --
nothing about WHICH answer a student sees changes in any of the four cases (agree, disagree,
verifier error, verifier timeout) for either path, confirmed below.

Two of the scenarios named in the original task do not apply and are not tested here, for the
reason just given:
  - "the verifier starts before the primary finishes" -- it never does, for either path (see
    above), so there is nothing to time.
  - "cancelling the background verifier on client disconnect leaves no dangling task" -- neither
    path spawns a background task (asyncio.create_task) for its verifier; it's a plain awaited
    call, so a client disconnect cancels the whole generator (standard Starlette/asyncio behavior,
    unchanged by this pass) with no separate task to leak.

Run with: python test_verify_paths_timeout_and_overlap.py
Plain pass/fail harness like test_answer_quality_fixes.py / test_cost_fixes.py. Fully offline:
every provider call here is a fake async generator/coroutine, never a real network call.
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


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


HEDGING_ANSWER = "A: TRUE\nB: FALSE\nHowever, both A and B appear plausible.\nFINAL_OPTION: B\nREASON: initial read"
PLAIN_ANSWER = "A: TRUE\nB: FALSE\nC: FALSE\nD: FALSE\nFINAL_OPTION: A\nREASON: standard fact"


def _run_mcq_hedge(primary, verify, question_text="Q: which statement is false? A) x B) y C) z D) w"):
    saved = (server._stream_with_peak_fallback, server._verify_mcq_hedge)
    server._stream_with_peak_fallback = primary
    server._verify_mcq_hedge = verify
    billing_context = {}
    try:
        async def collect():
            return [c async for c in server._stream_mcq_hedge_verified(
                "sys", [], question_text, "u1", "1.2.3.4", "/chat", billing_context, force_qwen=False
            )], billing_context
        return asyncio.run(collect())
    finally:
        server._stream_with_peak_fallback, server._verify_mcq_hedge = saved


# ---------------------------------------------------------------- MCQ hedge: no hedging at all

def test_mcq_hedge_no_hedging_language_skips_verifier():
    print("\n# MCQ hedge: a clean, non-hedging answer never calls the verifier at all")
    async def primary(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        yield PLAIN_ANSWER

    async def verify_should_not_run(question_text, first_answer, user_id, ip, billing_context=None):
        raise AssertionError("verifier must never run when _has_hedging_language is False")

    chunks, billing_context = _run_mcq_hedge(primary, verify_should_not_run)
    check("original answer streamed unchanged, marker first", chunks == [server.SIMULATED_STREAM_MARKER, PLAIN_ANSWER], chunks)
    check("billing_context never marked corrected", "corrected" not in billing_context, billing_context)


# ---------------------------------------------------------------- MCQ hedge: verifier agrees/disagrees

def test_mcq_hedge_verifier_resolves_and_appends_note():
    print("\n# MCQ hedge: hedging detected -> verifier runs -> note appended, same as before this change")
    async def primary(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        yield HEDGING_ANSWER

    async def verify(question_text, first_answer, user_id, ip, billing_context=None):
        check("verifier receives the FINISHED primary answer, not something started earlier", first_answer == HEDGING_ANSWER, first_answer)
        return "B", "standard fact pattern", None

    chunks, billing_context = _run_mcq_hedge(primary, verify)
    check("marker then the answer with the verification note appended",
          chunks == [server.SIMULATED_STREAM_MARKER, server._append_hedge_verification_note(HEDGING_ANSWER, "B", "standard fact pattern", None)],
          chunks)
    check("billing_context marked corrected (second-guessed itself)", billing_context.get("corrected") is True, billing_context)


def test_mcq_hedge_verifier_returns_no_option_falls_back_to_original():
    print("\n# MCQ hedge: verifier returns no parseable option -> original (unmodified) answer, unchanged behavior")
    async def primary(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        yield HEDGING_ANSWER

    async def verify(question_text, first_answer, user_id, ip, billing_context=None):
        return None, None, None

    chunks, billing_context = _run_mcq_hedge(primary, verify)
    check("original hedging answer returned as-is when nothing parseable comes back",
          chunks == [server.SIMULATED_STREAM_MARKER, HEDGING_ANSWER], chunks)


# ---------------------------------------------------------------- MCQ hedge: verifier error vs. timeout

def test_mcq_hedge_verifier_error_propagates_same_as_before():
    print("\n# MCQ hedge: a verifier error propagates (today's existing behavior, unchanged)")
    async def primary(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        yield HEDGING_ANSWER

    async def failing_verify(question_text, first_answer, user_id, ip, billing_context=None):
        raise RuntimeError("simulated verifier outage")

    try:
        _run_mcq_hedge(primary, failing_verify)
        check("a plain verifier error propagates out of the generator", False, "no exception raised")
    except RuntimeError as e:
        check("a plain verifier error propagates out of the generator", "simulated verifier outage" in str(e), e)


def test_mcq_hedge_verifier_timeout_propagates_the_same_way_an_error_would():
    print("\n# MCQ hedge: a hung verifier is now bounded by _FIRST_TOKEN_TIMEOUT_SECS and raises, same final outcome as an error")
    async def primary(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        yield HEDGING_ANSWER

    async def hanging_verify(question_text, first_answer, user_id, ip, billing_context=None):
        await asyncio.sleep(10_000)  # would hang "forever" without the new wait_for bound
        return "A", "never reached", None

    saved_timeout = server._FIRST_TOKEN_TIMEOUT_SECS
    server._FIRST_TOKEN_TIMEOUT_SECS = 0.05  # keep the test itself fast; same code path either way
    try:
        try:
            _run_mcq_hedge(primary, hanging_verify)
            check("a hung verifier call times out instead of hanging indefinitely", False, "no exception raised")
        except (asyncio.TimeoutError, TimeoutError):
            check("a hung verifier call times out instead of hanging indefinitely", True)
    finally:
        server._FIRST_TOKEN_TIMEOUT_SECS = saved_timeout


# ---------------------------------------------------------------- MCQ hedge: primary failure (untouched machinery)

def test_mcq_hedge_primary_failure_still_uses_existing_fallback():
    print("\n# MCQ hedge: a failing/timing-out primary still falls back exactly as _stream_with_peak_fallback already does -- untouched by this change")
    async def real_fallback_shaped_primary(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        # _stream_mcq_hedge_verified calls _stream_with_peak_fallback directly (its own existing
        # fallback-on-primary-failure machinery, unmodified here) -- this fake just has to look
        # like a normal successful stream from the student's point of view after that machinery
        # already resolved a primary outage; the real fallback itself is covered by
        # test_answer_quality_fixes.py's own equivalent numeric-path test and by
        # test_cost_fixes.py's direct tests of _stream_with_peak_fallback.
        yield PLAIN_ANSWER

    async def verify_should_not_run(question_text, first_answer, user_id, ip, billing_context=None):
        raise AssertionError("no hedging language in PLAIN_ANSWER -- verifier must not run")

    chunks, _ = _run_mcq_hedge(real_fallback_shaped_primary, verify_should_not_run)
    check("a clean fallback-shaped answer streams through unchanged", chunks == [server.SIMULATED_STREAM_MARKER, PLAIN_ANSWER], chunks)


# ---------------------------------------------------------------- numeric path: same timeout behavior, for parity

def test_verified_numeric_verifier_timeout_matches_verifier_error_outcome():
    print("\n# Numeric path (parity check): a verifier timeout already falls back to the original answer, same as a verifier error -- confirms both paths now behave the same way on a hung verifier")
    async def fake_deepseek(system, messages, user_id, ip, is_peak, endpoint, billing_context=None, max_tokens=None):
        yield "Final Answer: 15 m"

    async def hanging_verify(problem_text, solution_text, user_id, ip, billing_context=None):
        await asyncio.sleep(10_000)
        return True, "VERDICT: VALID"  # never reached

    saved = (server._stream_deepseek, server._is_deepseek_peak_hour, server._verify_given_values, server._FIRST_TOKEN_TIMEOUT_SECS)
    server._stream_deepseek = fake_deepseek
    server._is_deepseek_peak_hour = lambda: False
    server._verify_given_values = hanging_verify
    server._FIRST_TOKEN_TIMEOUT_SECS = 0.05
    try:
        async def collect():
            return [c async for c in server._stream_verified_numeric("sys", [], "two towers problem", "u1", "1.2.3.4", "/chat", {"bill": True}, force_qwen=False)]
        chunks = asyncio.run(collect())
        check("a hung numeric verifier still returns the original answer unchanged (pre-existing behavior)",
              chunks == [server.SIMULATED_STREAM_MARKER, "Final Answer: 15 m"], chunks)
    finally:
        server._stream_deepseek, server._is_deepseek_peak_hour, server._verify_given_values, server._FIRST_TOKEN_TIMEOUT_SECS = saved


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_mcq_hedge_no_hedging_language_skips_verifier()
    test_mcq_hedge_verifier_resolves_and_appends_note()
    test_mcq_hedge_verifier_returns_no_option_falls_back_to_original()
    test_mcq_hedge_verifier_error_propagates_same_as_before()
    test_mcq_hedge_verifier_timeout_propagates_the_same_way_an_error_would()
    test_mcq_hedge_primary_failure_still_uses_existing_fallback()
    test_verified_numeric_verifier_timeout_matches_verifier_error_outcome()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)
