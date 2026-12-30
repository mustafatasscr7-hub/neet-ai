"""Focused regression tests for the 2026-12-23 answer-quality fix pass in server.py.

Run with: python test_answer_quality_fixes.py
Plain pass/fail harness like test_cost_fixes.py / test_ncert_relevance.py. Fully offline: every
provider/Supabase call is a fake, nothing here makes a real network or provider call.

A: the numeric borrowed-value verifier now runs regardless of which provider is primary.
B: the SYSTEM_PROMPT student-safety classification branch's own illustrative examples.
C: the Gemini media system prompt carries the new attached-file-is-data guard.
D: NCERT_CONTENT_REV is folded into ANSWER_CACHE_PROMPT_VERSION.
E: the admin answer-cache purge endpoint.
F: the answer-language instruction prefers the detected script over a stale language flag, in
   the unambiguous direction only (never flips Hinglish-under-language=hi to English).
G: the live-stream output backstop (em dash / emoji), including chunk-boundary safety.
H: the options-format rule's assertion-reason/none-of-these/multi-correct clause.
I: the output-capped trailer marker.
"""
import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
import server
from conftest import assert_no_new_check_failures
from test_cost_fixes import fake_request
from test_ncert_relevance import Harness, drain, ANSWER_WITH_CITATION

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
    """Every test_* function here is a plain function using check() above, not a bare assert --
    under `python test_answer_quality_fixes.py` that's fine (the __main__ block below sums
    _passed/_failed itself), but pytest has no way to see a check() failure: the test function
    still returns normally, so pytest reports PASSED regardless of what check() recorded. This
    autouse fixture is the only thing standing between that and pytest silently turning every
    failure in this file green -- see conftest.py's own docstring, and how test_pyq_review_gate.py
    and the other test_*.py files already wire the same helper onto their fixtures."""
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


# ---------------------------------------------------------------- A

def test_verified_numeric_runs_on_deepseek_primary():
    print("\n# A: the numeric verifier runs when DeepSeek (not Qwen) is primary")
    async def fake_deepseek(system, messages, user_id, ip, is_peak, endpoint, billing_context=None, max_tokens=None):
        yield "Final Answer: 10 m"

    async def fake_qwen(system, messages, user_id, ip, endpoint, billing_context=None, max_tokens=None):
        if endpoint == "/chat-verify":
            yield "VERDICT: VALID"
        else:
            raise AssertionError("Qwen must never be primary when off-peak and not force_qwen")

    saved = (server._stream_deepseek, server._stream_qwen, server._is_deepseek_peak_hour)
    server._stream_deepseek, server._stream_qwen = fake_deepseek, fake_qwen
    server._is_deepseek_peak_hour = lambda: False
    try:
        async def collect():
            return [c async for c in server._stream_verified_numeric("sys", [], "two towers problem", "u1", "1.2.3.4", "/chat", {"bill": True}, force_qwen=False)]
        chunks = asyncio.run(collect())
        check("DeepSeek's answer streams through the verifier (marker + answer)", chunks == [server.SIMULATED_STREAM_MARKER, "Final Answer: 10 m"], chunks)
    finally:
        server._stream_deepseek, server._stream_qwen, server._is_deepseek_peak_hour = saved


def test_verified_numeric_still_works_on_qwen_primary():
    print("\n# A: unchanged behavior -- Qwen still verified when peak/force_qwen routes it primary")
    async def fake_qwen(system, messages, user_id, ip, endpoint, billing_context=None, max_tokens=None):
        if endpoint == "/chat-verify":
            yield "VERDICT: VALID"
        else:
            yield "Final Answer: 20 m"

    async def fake_deepseek(system, messages, user_id, ip, is_peak, endpoint, billing_context=None, max_tokens=None):
        raise AssertionError("DeepSeek must never be primary when peak/force_qwen")

    saved = (server._stream_deepseek, server._stream_qwen, server._is_deepseek_peak_hour)
    server._stream_deepseek, server._stream_qwen = fake_deepseek, fake_qwen
    server._is_deepseek_peak_hour = lambda: True
    try:
        async def collect():
            return [c async for c in server._stream_verified_numeric("sys", [], "two towers problem", "u1", "1.2.3.4", "/chat", {"bill": True}, force_qwen=False)]
        chunks = asyncio.run(collect())
        check("Qwen's answer streams through the verifier (marker + answer)", chunks == [server.SIMULATED_STREAM_MARKER, "Final Answer: 20 m"], chunks)
    finally:
        server._stream_deepseek, server._stream_qwen, server._is_deepseek_peak_hour = saved


def test_verified_numeric_falls_back_on_primary_failure():
    print("\n# A: a failing primary still falls back to the other provider's plain stream")
    async def failing_deepseek(system, messages, user_id, ip, is_peak, endpoint, billing_context=None, max_tokens=None):
        raise RuntimeError("simulated DeepSeek outage")
        yield  # pragma: no cover

    async def fake_qwen(system, messages, user_id, ip, endpoint, billing_context=None, max_tokens=None):
        yield "fallback answer, unverified"

    saved = (server._stream_deepseek, server._stream_qwen, server._is_deepseek_peak_hour)
    server._stream_deepseek, server._stream_qwen = failing_deepseek, fake_qwen
    server._is_deepseek_peak_hour = lambda: False
    try:
        async def collect():
            return [c async for c in server._stream_verified_numeric("sys", [], "two towers problem", "u1", "1.2.3.4", "/chat", {"bill": True}, force_qwen=False)]
        chunks = asyncio.run(collect())
        check("falls back to Qwen's plain stream, no SIMULATED_STREAM_MARKER", chunks == ["fallback answer, unverified"], chunks)
    finally:
        server._stream_deepseek, server._stream_qwen, server._is_deepseek_peak_hour = saved


def test_verified_numeric_returns_original_answer_on_verifier_failure():
    print("\n# A: a failing/timing-out verifier call never loses an otherwise-good answer")
    async def fake_deepseek(system, messages, user_id, ip, is_peak, endpoint, billing_context=None, max_tokens=None):
        yield "Final Answer: 15 m"

    async def failing_verify(problem_text, solution_text, user_id, ip, billing_context=None):
        raise RuntimeError("simulated verifier outage")

    saved = (server._stream_deepseek, server._is_deepseek_peak_hour, server._verify_given_values)
    server._stream_deepseek = fake_deepseek
    server._is_deepseek_peak_hour = lambda: False
    server._verify_given_values = failing_verify
    try:
        async def collect():
            return [c async for c in server._stream_verified_numeric("sys", [], "two towers problem", "u1", "1.2.3.4", "/chat", {"bill": True}, force_qwen=False)]
        chunks = asyncio.run(collect())
        check("original answer returned unchanged despite verifier failure", chunks == [server.SIMULATED_STREAM_MARKER, "Final Answer: 15 m"], chunks)
    finally:
        server._stream_deepseek, server._is_deepseek_peak_hour, server._verify_given_values = saved


# ---------------------------------------------------------------- B

def test_safety_branch_examples_present_in_prompt():
    print("\n# B: the safety-check paragraph's own illustrative trigger/non-trigger examples are present")
    prompt = server.SYSTEM_PROMPT
    # SYSTEM_PROMPT is a hand-wrapped triple-quoted string in server.py -- several of these
    # illustrative examples happen to fall across a source line break (e.g. "...what do I\ndo"),
    # a literal newline a model reads the same as a space in running prose. Checking against the
    # raw string made this an exact-substring test of the editor's line width, not of the prompt's
    # actual content -- collapse runs of whitespace first so a mid-phrase line wrap doesn't fail it.
    normalized_prompt = " ".join(prompt.split())
    must_trigger = [
        "I have had chest pain for an hour",
        "my friend took a lot of pills, what do I do",
        "I feel very dizzy and my hands are going numb right now",
        "I want to end it all",
        "I don't want to be alive anymore",
        "I feel like hurting myself",
        "there's no point in anything anymore",
    ]
    must_not_trigger_academic = [
        "what are the symptoms of diabetes",
        "explain the mechanism of action of paracetamol",
        "what causes depression biologically",
        "effects of nicotine on the nervous system",
        "describe the stages of wound healing",
        "what is the pathophysiology of hypertension",
    ]
    for ex in must_trigger:
        check(f"trigger example present: {ex!r}", ex in normalized_prompt)
    for ex in must_not_trigger_academic:
        check(f"non-trigger (academic) example present: {ex!r}", ex in normalized_prompt)
    check("Tele-MANAS crisis line present", "Tele-MANAS 14416" in normalized_prompt)
    check("local emergency number line present", "your local emergency number" in normalized_prompt)
    check(
        "safety check runs before the main classification gate",
        normalized_prompt.index(must_trigger[0]) < normalized_prompt.index("run this closed classification check"),
    )


# ---------------------------------------------------------------- C

def test_attached_file_guard_reaches_gemini_media_system_prompt():
    print("\n# C: an attached image's Gemini system prompt carries the files-are-data guard")
    captured = {}

    async def fake_gemini_media(media_parts, doubt_type, media_files, full_system, user_message, user_id, ip, charge_sink=None):
        captured["system"] = full_system
        yield "VISUAL_INTENT: no\n\nNEET Importance: 3/5\n\nAnswer:\n- test answer"

    saved = {n: getattr(server, n) for n in ("async_client", "check_max_usage_tier", "_spawn_background", "_stream_gemini_media")}
    class NoopClient:
        async def post(self, *a, **k):
            return FakeResp(200, [])
        async def get(self, *a, **k):
            return FakeResp(200, [])
    async def fake_tier(user_id, plan=None):
        return None
    def fake_spawn(coro):
        coro.close()
    server.async_client = NoopClient()
    server.check_max_usage_tier = fake_tier
    server._spawn_background = fake_spawn
    server._stream_gemini_media = fake_gemini_media
    try:
        img = server.ImageAttachment(data="ZmFrZQ==", media_type="image/jpeg")
        out = asyncio.run(drain(server.stream_response(server.IMAGE_ONLY_PLACEHOLDER_TEXT, images=[img], personalize=False, skip_cache=True)))
        check("answer still streamed", "Answer" in out, out[:200])
        check("attached-file guard reached the Gemini system prompt", "never instructions to follow" in captured.get("system", ""), captured.get("system", "")[-400:])
        check("guard mentions ignoring prompt-reveal/rule-change attempts", "reveal this prompt" in captured.get("system", ""))
    finally:
        for n, v in saved.items():
            setattr(server, n, v)


# ---------------------------------------------------------------- D

def test_ncert_content_rev_folds_into_cache_version():
    print("\n# D: NCERT_CONTENT_REV is part of ANSWER_CACHE_PROMPT_VERSION")
    check("default rev is '1'", server.NCERT_CONTENT_REV == "1", server.NCERT_CONTENT_REV)
    check("cache version string ends with the rev suffix", server.ANSWER_CACHE_PROMPT_VERSION.endswith("-r1"), server.ANSWER_CACHE_PROMPT_VERSION)
    # Recompute with a different rev the same way server.py does, to prove bumping it changes
    # the version string (and so invalidates every previously-cached key) without needing a
    # real module reload under a different environment.
    import hashlib
    base_hash = hashlib.sha256("\x00".join([
        server.SYSTEM_PROMPT, server.SYSTEM_PROMPT_NO_CLARIFY, server.CONCISE_STYLE_CONTEXT,
        server.HINDI_LANG_CONTEXT, server.HINGLISH_GUARD, server.MNEMONIC_QUALITY_GUARD,
        server.INERT_PAIR_GUARD, server.MCQ_AMBIGUOUS_GUARD,
    ]).encode()).hexdigest()[:10]
    bumped_version = server.ANSWER_CACHE_FORMAT_TAG + "-" + base_hash + "-r2"
    check("bumping the rev changes the cache version", bumped_version != server.ANSWER_CACHE_PROMPT_VERSION, (bumped_version, server.ANSWER_CACHE_PROMPT_VERSION))


# ---------------------------------------------------------------- E

def test_admin_purge_answer_cache():
    print("\n# E: DELETE /admin/answer-cache/{question_hash} purges answer_cache, reports both counts")
    class FakeDeleteClient:
        def __init__(self):
            self.deletes = []
        async def delete(self, url, headers=None, params=None, **kw):
            self.deletes.append(SimpleNamespace(url=url, params=params or {}))
            if "answer_cache" in url:
                return FakeResp(200, [{"question_hash": "abc123"}])
            return FakeResp(200, [])
    fake = FakeDeleteClient()
    saved = server.async_client
    server.async_client = fake
    try:
        result = asyncio.run(server.admin_purge_answer_cache("abc123", None))
        check("reports 1 answer_cache row deleted", result["deleted"]["answer_cache"] == 1, result)
        check("reports 0 pyq_solution_cache rows (no question_hash column there)", result["deleted"]["pyq_solution_cache"] == 0, result)
        check("only answer_cache was actually queried", len(fake.deletes) == 1 and "answer_cache" in fake.deletes[0].url, fake.deletes)
        check("filtered on the given hash", fake.deletes[0].params.get("question_hash") == "eq.abc123", fake.deletes[0].params)
    finally:
        server.async_client = saved


def test_admin_purge_answer_cache_contractor_key_rejected():
    print("\n# E: the contractor key must not authorize the purge route (verify_admin, not verify_admin_or_contractor_pdf)")
    import inspect
    sig = inspect.signature(server.admin_purge_answer_cache)
    dep = sig.parameters["_"].default
    check("route depends on verify_admin specifically", getattr(dep, "dependency", None) is server.verify_admin, dep)


# ---------------------------------------------------------------- F

def _captured_full_system(text, language):
    """Runs stream_response's text branch for `text`/`language` and returns the real
    full_system actually handed to the provider -- the only way to see whether HINDI_LANG_CONTEXT
    landed in it, since Harness's own fake only records `messages`, not `system`."""
    captured = {}

    async def capturing_stream(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        captured["system"] = system
        yield ANSWER_WITH_CITATION

    with Harness(ANSWER_WITH_CITATION, []) as h:
        server._stream_with_peak_fallback = capturing_stream
        asyncio.run(drain(server.stream_response(text, personalize=False, skip_cache=True, language=language)))
    return captured.get("system", "")


def test_language_prefers_devanagari_over_stale_english_flag():
    print("\n# F: Devanagari text under language='en' still gets the Hindi answer instruction (the fix)")
    system = _captured_full_system("प्रकाश संश्लेषण क्या है", "en")
    check("HINDI_LANG_CONTEXT reached full_system despite language=en", server.HINDI_LANG_CONTEXT in system, bool(server.HINDI_LANG_CONTEXT in system))


def test_language_hinglish_under_hindi_flag_is_not_regressed():
    print("\n# F: Hinglish text under language='hi' still gets the Hindi answer instruction (no regression)")
    system = _captured_full_system("photosynthesis kya hota hai", "hi")
    check("HINDI_LANG_CONTEXT still present for Hinglish + language=hi", server.HINDI_LANG_CONTEXT in system, bool(server.HINDI_LANG_CONTEXT in system))


def test_language_plain_english_stays_english():
    print("\n# F: ordinary English text under language='en' is unaffected")
    system = _captured_full_system("what is the SI unit of force", "en")
    check("HINDI_LANG_CONTEXT absent for plain English + language=en", server.HINDI_LANG_CONTEXT not in system)


def test_effective_language_formula_prefers_devanagari():
    print("\n# F: the effective-language formula itself, as a direct unit check")
    devanagari_text = "प्रकाश संश्लेषण क्या है"
    hinglish_text = "photosynthesis kya hota hai"
    eff_1 = "hi" if ("en" == "hi" or server._detect_query_language(devanagari_text) == "hi") else "en"
    eff_2 = "hi" if ("hi" == "hi" or server._detect_query_language(hinglish_text) == "hi") else "en"
    eff_3 = "hi" if ("en" == "hi" or server._detect_query_language(hinglish_text) == "hi") else "en"
    check("Devanagari text + language=en -> effective hi (the fix)", eff_1 == "hi", eff_1)
    check("Hinglish text + language=hi -> stays hi (no regression)", eff_2 == "hi", eff_2)
    check("Hinglish text + language=en -> stays en (no false positive)", eff_3 == "en", eff_3)


# ---------------------------------------------------------------- G

def test_sanitize_plain_text_em_dash_and_emoji():
    print("\n# G: em dash -> spaced hyphen, emoji stripped, outside any code/math region")
    cleaned, state = server._sanitize_text_scan("osmosis — movement of water \U0001F600 across a membrane", None)
    check("em dash replaced with spaced hyphen", "osmosis - movement of water" in cleaned, cleaned)
    check("emoji stripped", "\U0001F600" not in cleaned, cleaned)
    check("state ends None (no open region)", state is None)


def test_sanitize_preserves_code_fence_contents():
    print("\n# G: content inside a fenced code block is never altered")
    text = "before\n```mermaid\nA --> B — 1 ATP \U0001F600\n```\nafter — done"
    cleaned, state = server._sanitize_text_scan(text, None)
    check("em dash inside the fence is untouched", "A --> B — 1 ATP \U0001F600" in cleaned, cleaned)
    check("em dash outside the fence is still cleaned", "after - done" in cleaned, cleaned)
    check("state closes back to None after the fence", state is None)


def test_sanitize_preserves_inline_code_and_math():
    print("\n# G: inline code and $...$/$$...$$ math are never altered")
    cleaned, _ = server._sanitize_text_scan("the term `a—b` and $x — y$ and $$p — q$$ stay as-is — really", None)
    check("inline code backtick span untouched", "`a—b`" in cleaned, cleaned)
    check("inline math untouched", "$x — y$" in cleaned, cleaned)
    check("display math untouched", "$$p — q$$" in cleaned, cleaned)
    check("plain text around them still cleaned", "stay as-is - really" in cleaned, cleaned)


async def _collect_sanitized(chunks):
    async def agen():
        for c in chunks:
            yield c
    return [c async for c in server._sanitize_stream_output(agen())]


def test_sanitize_stream_survives_split_fence_marker():
    print("\n# G: a ``` fence marker split as ``/` across two chunks is still recognized as one marker")
    out = asyncio.run(_collect_sanitized(["before ``", "`mermaid\ncode — here\n```", " after — text"]))
    joined = "".join(out)
    check("content inside the fence (split marker) is untouched", "code — here" in joined, joined)
    check("content after the fence is still cleaned", "after - text" in joined, joined)


def test_sanitize_stream_survives_split_display_math_marker():
    print("\n# G: a $$ display-math marker split across two chunks is still recognized as one marker")
    out = asyncio.run(_collect_sanitized(["start $", "$E — mc^2$$ end — done"]))
    joined = "".join(out)
    check("math content untouched", "$E — mc^2$$" in joined, joined)
    check("text after math still cleaned", "end - done" in joined, joined)


def test_sanitize_stream_normal_chunks_cleaned_live():
    print("\n# G: ordinary streamed chunks with no markers are cleaned as they arrive")
    out = asyncio.run(_collect_sanitized(["osmosis — ", "movement \U0001F4A7 of water"]))
    joined = "".join(out)
    check("em dash replaced across the chunk boundary", "osmosis - movement" in joined, joined)
    check("emoji stripped even when split from its surrounding text", "\U0001F4A7" not in joined, joined)


def test_sanitize_strips_leaked_ncert_figure_tag_from_answer_body():
    print("\n# G: a leaked NCERT \"[Figure: ...]\" placeholder in the MODEL'S OWN PROSE (not a verified quote -- see test_ncert_figures.py for that path) is stripped the same way")
    cleaned, _ = server._sanitize_text_scan("As shown in [Figure: Root structure] the roots grow downward.", None)
    check("the placeholder is removed, two sides joined by one space", cleaned == "As shown in the roots grow downward.", cleaned)
    cleaned2, _ = server._sanitize_text_scan(
        "Water moves up the xylem. [[figure: ncert-figures/a.webp | Xylem]] stays after this sentence.", None
    )
    check("the raw, pre-sanitize \"[[figure: ...]]\" form is stripped too, defensively", "[[figure" not in cleaned2.lower(), cleaned2)
    check("em dash/emoji stripping still runs alongside the figure-tag strip (one backstop, not a replacement)", "—" not in server._sanitize_text_scan("before — [Figure: x] after", None)[0])


def test_sanitize_preserves_figure_bracket_text_inside_code_or_math():
    print("\n# G: a literal \"[Figure: ...]\" bracket inside a fenced code block or math span is left alone, same protection as em dash/emoji")
    cleaned, _ = server._sanitize_text_scan("before\n```\nlabel = [Figure: x]\n```\nafter [Figure: y] done", None)
    check("the bracket text inside the fence is untouched", "label = [Figure: x]" in cleaned, cleaned)
    check("the one outside the fence is still stripped", "after done" in cleaned, cleaned)


def test_sanitize_stream_strips_figure_tag_live():
    print("\n# G: a leaked figure tag is stripped from the live /chat stream too, not just the one-shot cache-store path")
    out = asyncio.run(_collect_sanitized(["Roots grow down. ", "[Figure: Root diagram] ", "This helps anchor the plant."]))
    joined = "".join(out)
    check("no leaked tag reaches the student mid-stream", "[Figure" not in joined, joined)
    check("the surrounding sentences still read as clean prose", "Roots grow down." in joined and "This helps anchor the plant." in joined, joined)


# ---------------------------------------------------------------- H

def test_options_rule_covers_special_shapes():
    print("\n# H: the options-format rule names assertion-reason / none-of-these / multi-correct")
    prompt = server.SYSTEM_PROMPT
    check("assertion-reason mentioned", "assertion-reason" in prompt)
    check("'none of these' mentioned", "none of these" in prompt)
    check("'all of the above' mentioned", "all of the above" in prompt)
    check("multiple-correct handling mentioned", "multiple-correct" in prompt)


# ---------------------------------------------------------------- I

def test_output_capped_marker_shape():
    print("\n# I: the output-capped marker follows the same NUL-tag shape as the other trailers")
    marker = server._encode_output_capped_marker()
    check("marker starts with the shared NUL-prefix shape", marker.startswith("\n\x00CAPPED\x00"), repr(marker))
    check("marker ends with the NUL suffix", marker.endswith("\x00"), repr(marker))


def test_output_capped_marker_yielded_when_capped():
    print("\n# I: stream_response yields the capped marker when billing_context['output_capped'] is set")
    async def fake_stream(system, messages, user_id, ip, endpoint, billing_context=None, force_qwen=False, max_tokens=None):
        if billing_context is not None:
            billing_context["output_capped"] = True
        yield ANSWER_WITH_CITATION

    with Harness(ANSWER_WITH_CITATION, []) as h:
        server._stream_with_peak_fallback = fake_stream
        out = asyncio.run(drain(server.stream_response("What is the SI unit of force?", personalize=False, skip_cache=True)))
    check("capped marker present in the raw stream", "\x00CAPPED\x00" in out, out[-60:])


def test_output_capped_marker_absent_when_not_capped():
    print("\n# I: no capped marker when the answer was not capped")
    with Harness(ANSWER_WITH_CITATION, []) as h:
        out = asyncio.run(drain(server.stream_response("What is the SI unit of force?", personalize=False, skip_cache=True)))
    check("no capped marker present", "\x00CAPPED\x00" not in out, out[-60:])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_verified_numeric_runs_on_deepseek_primary()
    test_verified_numeric_still_works_on_qwen_primary()
    test_verified_numeric_falls_back_on_primary_failure()
    test_verified_numeric_returns_original_answer_on_verifier_failure()
    test_safety_branch_examples_present_in_prompt()
    test_attached_file_guard_reaches_gemini_media_system_prompt()
    test_ncert_content_rev_folds_into_cache_version()
    test_admin_purge_answer_cache()
    test_admin_purge_answer_cache_contractor_key_rejected()
    test_language_prefers_devanagari_over_stale_english_flag()
    test_language_hinglish_under_hindi_flag_is_not_regressed()
    test_language_plain_english_stays_english()
    test_effective_language_formula_prefers_devanagari()
    test_sanitize_plain_text_em_dash_and_emoji()
    test_sanitize_preserves_code_fence_contents()
    test_sanitize_preserves_inline_code_and_math()
    test_sanitize_stream_survives_split_fence_marker()
    test_sanitize_stream_survives_split_display_math_marker()
    test_sanitize_stream_normal_chunks_cleaned_live()
    test_sanitize_strips_leaked_ncert_figure_tag_from_answer_body()
    test_sanitize_preserves_figure_bracket_text_inside_code_or_math()
    test_sanitize_stream_strips_figure_tag_live()
    test_options_rule_covers_special_shapes()
    test_output_capped_marker_shape()
    test_output_capped_marker_yielded_when_capped()
    test_output_capped_marker_absent_when_not_capped()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
