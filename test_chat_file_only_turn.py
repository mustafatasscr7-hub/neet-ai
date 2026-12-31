"""Regression tests for the "file-only turn" fix in server.py.

Bug report: a student attaching a PDF (e.g. a 27-page practice set, mostly repeated MCQs, plus
two figure pages) and sending it with NO text got a random question from it answered as if
that's what they'd asked, complete with a rating row and a "Previous Year Questions" button. A
file sent with no instruction must never be answered as if a question was asked.

A: _is_file_only_turn itself -- the detection helper, covering both empty text and chat.html's
   own IMAGE_ONLY_PLACEHOLDER_TEXT auto-filled caption (sent for ANY attachment type with a blank
   compose box, not just images -- this is why the helper checks `images or pdf`, not just
   `images`, unlike the old (narrower) skip_ncert_search check it also fixes -- see D).
B: a fresh PDF with no text gets the FILE_SUMMARY_MARKER + describe-and-ask instruction, and the
   multiple-choice answer-first rule (mcq_context) is suppressed for that same turn.
C: that same turn never reaches _answer_cache_store at all (media doubts never go through the
   shared cache to begin with -- this just confirms the file-only case is no exception).
D: skip_ncert_search now covers a PDF-only blank turn too (previously images-only), so NCERT
   retrieval is never run for it -- real server.py bug this task's own "keep token use low"
   requirement surfaced; search_ncert_for_chat must never be called for this request shape.
E: a normal media turn WITH real text is completely unaffected -- no FILE_SUMMARY marker, no
   suppressed mcq_context, NCERT retrieval/personalization gating untouched.
F: PDF_QUESTION_HANDLING_CONTEXT (quote-the-question-before-answering, batch-solve formatting)
   reaches the system prompt on an ordinary (non-file-only) PDF turn.
G: SYSTEM_PROMPT itself is untouched by this change (its hash is pinned) -- same check
   test_system_prompt_unchanged.py already runs, repeated here as a direct sanity check tied to
   this task's own instructions.

Plain pass/fail harness, same style as test_answer_quality_fixes.py / test_cost_fixes.py /
test_ncert_relevance.py. Fully offline: every provider/Supabase call is a fake, nothing here
makes a real network or provider call.

Run with: .venv/Scripts/python.exe test_chat_file_only_turn.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server
from test_ncert_relevance import drain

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


class NoopClient:
    async def post(self, *a, **k):
        return FakeResp(200, [])

    async def get(self, *a, **k):
        return FakeResp(200, [])


def patch_server(**overrides):
    """Context-manager-free save/restore helper, same shape test_answer_quality_fixes.py's own
    inline save/finally blocks use -- returns the saved originals to restore in a finally."""
    saved = {n: getattr(server, n) for n in overrides}
    for n, v in overrides.items():
        setattr(server, n, v)
    return saved


def restore(saved):
    for n, v in saved.items():
        setattr(server, n, v)


# ---------------------------------------------------------------- A

def test_is_file_only_turn_detection():
    print("\n# A: _is_file_only_turn detects a blank-text attachment, image or PDF, and nothing else")
    f = server._is_file_only_turn
    PH = server.IMAGE_ONLY_PLACEHOLDER_TEXT
    check("PDF + empty text -> True", f("", [], "cGRmZGF0YQ==") is True)
    check("PDF + whitespace-only text -> True", f("   \n  ", [], "cGRmZGF0YQ==") is True)
    check("PDF + the placeholder caption -> True (not images-only)", f(PH, [], "cGRmZGF0YQ==") is True)
    check("image + empty text -> True", f("", [server.ImageAttachment(data="ZmFrZQ==", media_type="image/jpeg")], None) is True)
    check("image + the placeholder caption -> True", f(PH, [server.ImageAttachment(data="ZmFrZQ==", media_type="image/jpeg")], None) is True)
    check("PDF + a real question -> False", f("What is Q5 about?", [], "cGRmZGF0YQ==") is False)
    check("no attachment at all, empty text -> False (not a file turn)", f("", [], None) is False)
    check("no attachment at all, placeholder-looking text typed by hand -> False", f(PH, [], None) is False)


# ---------------------------------------------------------------- B

def test_file_only_turn_prompt_shape():
    print("\n# B: a fresh PDF with no text gets the describe-and-ask instruction, never the MCQ answer-first rule")
    captured = {}

    async def fake_gemini_media(media_parts, doubt_type, media_files, full_system, user_message, user_id, ip, charge_sink=None):
        captured["system"] = full_system
        captured["user_message"] = user_message
        yield f"{server.FILE_SUMMARY_MARKER}\n\nThis is a 27-page NEET practice PDF with many repeated MCQs.\nWhat would you like to do?"

    saved = patch_server(
        async_client=NoopClient(),
        check_max_usage_tier=fake_tier,
        _spawn_background=(lambda coro: coro.close()),
        _stream_gemini_media=fake_gemini_media,
        _resolve_chat_pdfs=fake_resolve_chat_pdfs,
    )
    try:
        out = asyncio.run(drain(server.stream_response("", pdf="JVBERi1mYWtl", personalize=False, skip_cache=True)))
        check("the FILE_SUMMARY marker streams through to the student", server.FILE_SUMMARY_MARKER in out, out[:120])
        system = captured.get("system", "")
        check("the describe-and-ask instruction reached the system prompt", "THIS TURN IS A FILE WITH NO QUESTION ATTACHED" in system)
        check("the model is told not to solve/explain the question", "Do NOT solve, answer, or" in system and "explain any question from it" in system)
        check("the model is told to name repeats in one line", "repeats" in system.lower())
        check("the MCQ answer-first rule is suppressed for this turn", "MULTIPLE-CHOICE QUESTION ANSWER-FIRST RULE" not in system, system)
        check("the quote-the-question / batch-solve instruction is still present (it applies to later turns on this same file)", "ANSWERING ONE SPECIFIC QUESTION FROM AN ATTACHED FILE" in system)
    finally:
        restore(saved)


# ---------------------------------------------------------------- C

def test_file_only_turn_never_cached():
    print("\n# C: a file-only-turn reply never reaches _answer_cache_store")
    store_calls = []

    async def fake_gemini_media(media_parts, doubt_type, media_files, full_system, user_message, user_id, ip, charge_sink=None):
        yield f"{server.FILE_SUMMARY_MARKER}\n\nA short practice set.\nWhat would you like to do?"

    async def fake_store(cache_key, answer, language, answer_style):
        store_calls.append(answer)
        return True

    saved = patch_server(
        async_client=NoopClient(),
        check_max_usage_tier=fake_tier,
        _spawn_background=(lambda coro: coro.close()),
        _stream_gemini_media=fake_gemini_media,
        _resolve_chat_pdfs=fake_resolve_chat_pdfs,
        _answer_cache_store=fake_store,
    )
    try:
        asyncio.run(drain(server.stream_response("", pdf="JVBERi1mYWtl", personalize=False, skip_cache=True)))
        check("_answer_cache_store was never called for this turn", store_calls == [], store_calls)
    finally:
        restore(saved)


# ---------------------------------------------------------------- D

def test_file_only_turn_skips_ncert_search():
    print("\n# D: a blank PDF-only turn skips NCERT retrieval too (previously only images were covered)")
    search_calls = []

    async def fake_search(*a, **k):
        search_calls.append(a)
        return [], [], 0.0, {}

    async def fake_gemini_media(media_parts, doubt_type, media_files, full_system, user_message, user_id, ip, charge_sink=None):
        yield f"{server.FILE_SUMMARY_MARKER}\n\nA short practice set.\nWhat would you like to do?"

    saved = patch_server(
        async_client=NoopClient(),
        check_max_usage_tier=fake_tier,
        _spawn_background=(lambda coro: coro.close()),
        _stream_gemini_media=fake_gemini_media,
        _resolve_chat_pdfs=fake_resolve_chat_pdfs,
        _search_ncert_for_chat=fake_search,
    )
    try:
        asyncio.run(drain(server.stream_response("", pdf="JVBERi1mYWtl", personalize=False, skip_cache=True)))
        check("_search_ncert_for_chat was never called for a file-only PDF turn", search_calls == [], search_calls)
    finally:
        restore(saved)


# ---------------------------------------------------------------- E

def test_normal_media_turn_with_text_unaffected():
    print("\n# E: a normal PDF turn WITH a real question is completely unaffected")
    captured = {}

    async def fake_gemini_media(media_parts, doubt_type, media_files, full_system, user_message, user_id, ip, charge_sink=None):
        captured["system"] = full_system
        yield "VISUAL_INTENT: no\n\nNEET Importance: 3/5\n\n**Correct option: A) Mitochondria**\n- explanation"

    saved = patch_server(
        async_client=NoopClient(),
        check_max_usage_tier=fake_tier,
        _spawn_background=(lambda coro: coro.close()),
        _stream_gemini_media=fake_gemini_media,
        _resolve_chat_pdfs=fake_resolve_chat_pdfs,
    )
    try:
        out = asyncio.run(drain(server.stream_response("Which option is correct for Q5?", pdf="JVBERi1mYWtl", personalize=False, skip_cache=True)))
        check("the real answer streams through", "Mitochondria" in out, out[:200])
        system = captured.get("system", "")
        check("the FILE_SUMMARY instruction is absent for a real question", "THIS TURN IS A FILE WITH NO QUESTION ATTACHED" not in system)
        check("the MCQ answer-first rule is present as usual", "MULTIPLE-CHOICE QUESTION ANSWER-FIRST RULE" in system)
    finally:
        restore(saved)


# ---------------------------------------------------------------- F

def test_pdf_question_handling_context_present_on_ordinary_pdf_turn():
    print("\n# F: the quote-the-question / batch-solve instruction reaches an ordinary PDF turn's system prompt")
    captured = {}

    async def fake_gemini_media(media_parts, doubt_type, media_files, full_system, user_message, user_id, ip, charge_sink=None):
        captured["system"] = full_system
        yield "VISUAL_INTENT: no\n\nNEET Importance: 3/5\n\n**Correct option: A) Mitochondria**\n- explanation"

    saved = patch_server(
        async_client=NoopClient(),
        check_max_usage_tier=fake_tier,
        _spawn_background=(lambda coro: coro.close()),
        _stream_gemini_media=fake_gemini_media,
        _resolve_chat_pdfs=fake_resolve_chat_pdfs,
    )
    try:
        asyncio.run(drain(server.stream_response("What is Q12?", pdf="JVBERi1mYWtl", personalize=False, skip_cache=True)))
        system = captured.get("system", "")
        check("quote-the-question instruction present", "quoting that exact question from the file" in system)
        check("says so instead of guessing when the number isn't in the file", "say so plainly instead of guessing" in system)
        check("batch-solve instruction present", "SOLVING ALL OR MANY QUESTIONS FROM THE FILE AT ONCE" in system)
        check("repeats-mapped-to-one-answer instruction present", "same as Q5" in system)
        check("remaining-numbers-on-cutoff instruction present", "naming exactly which question numbers" in system)
    finally:
        restore(saved)


# ---------------------------------------------------------------- G

def test_system_prompt_hash_unchanged():
    print("\n# G: SYSTEM_PROMPT itself is untouched -- its hash is pinned, per-request instructions live in code instead")
    import hashlib
    check(
        "SYSTEM_PROMPT_HASH still matches a fresh hash of SYSTEM_PROMPT",
        server.SYSTEM_PROMPT_HASH == hashlib.sha256(server.SYSTEM_PROMPT.encode()).hexdigest(),
    )


async def fake_tier(user_id, plan=None):
    return None


async def fake_resolve_chat_pdfs(pdf_b64, pdf_name, pdf_ref, pdf_history, user_id, tier):
    r = server._ResolvedChatPdfs()
    if pdf_b64 or pdf_history:
        r.parts = ["fake-pdf-part"]
    return r


def main():
    test_is_file_only_turn_detection()
    test_file_only_turn_prompt_shape()
    test_file_only_turn_never_cached()
    test_file_only_turn_skips_ncert_search()
    test_normal_media_turn_with_text_unaffected()
    test_pdf_question_handling_context_present_on_ordinary_pdf_turn()
    test_system_prompt_hash_unchanged()

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
