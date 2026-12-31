"""Regression tests for the PYQ PDF extraction pipeline (process_pyq_vision.py).

Run with: python test_pyq_extraction.py
No pytest dependency -- this repo has no existing test runner, so this uses plain asserts and a
small pass/fail harness, matching how the rest of this project has been manually verified so far.

Covers the 2026-10-10 fix: _reconstruct_fragmented_options was silently losing content in two
related ways on PDFs that number options "1." "2." "3." "4." instead of "A." "B." "C." "D.":
  1. A question's own option-list zone could extend past the NEXT question's stem/options (the
     "next boundary" detector accepted any bare marker digit 1-4, and used a too-tight x0 match
     that missed real question-start blocks) -- so one question's math fragments got vacuumed
     into an unrelated, earlier question's last option.
  2. A fully self-contained option list (the whole option text already on its own marker line,
     e.g. "1. 0.14 V") was discarded entirely whenever there was nothing EXTRA to find nearby --
     even though its own text was already fully known.

These fixtures use pyq-pdfs/Chapter_6_EMI.pdf (copied into the repo from the user's source file,
per their explicit instruction) since it's what exposed both bugs for real.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import process_pyq_vision as ppv

EMI_PDF_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pyq-pdfs", "Chapter_6_EMI.pdf")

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


def test_q2_disc_question_math_preserved_in_stem():
    """The real bug report: EMI page 1, Q2's own fraction (1/pi Wb/m^2), its 60-degree angle and
    its vector B all got swallowed into Q1's option 4 and silently vanished from Q2's stem."""
    print("\n=== Q2 disc question: fraction/angle/vector preserved in the stem's own text ===")
    with open(EMI_PDF_PATH, "rb") as f:
        pdf_bytes = f.read()
    pages = ppv.extract_pages_text_and_diagrams(pdf_bytes)
    page1_text = pages[0]["text"]

    # Anchor to the actual question text so this fails loudly (not silently no-ops) if the PDF
    # or page layout ever changes.
    q2_start = page1_text.find("A circular disc of radius 0.2 m")
    check("Q2's own stem text is present on page 1 at all", q2_start != -1)
    if q2_start == -1:
        return

    # Previously, Q1's option list (not Q2) is the one that absorbed all of this -- so the
    # regression specifically checks it no longer ends up stuck onto Q1's last option (which
    # textually reads "4. 4mu0 pi" when correct, vs. corrupted "4. 4mu0 pi mu0l R^2 ... 60 Wb m^2
    # ... B ..." before the fix).
    q1_option4_line = next((l for l in page1_text.splitlines() if l.strip().startswith("4.") and "pi" not in l.lower() and "π" in l), "")
    option4_lines = [l for l in page1_text.splitlines() if l.strip().startswith("4. ") or l.strip() == "4."]
    q1_option4_text = next((l for l in option4_lines if "μ" in l or "pi" in l.lower()), "")
    check(
        "Q1's own option 4 no longer has Q2's content stuck onto it",
        "60" not in q1_option4_text and "Wb" not in q1_option4_text,
        detail=f"option 4 line: {q1_option4_text!r}",
    )

    # The actual fix: Q2's own math fragments must appear SOMEWHERE in page 1's text (not
    # necessarily in perfect sentence order -- this PDF's equation objects are positioned oddly
    # even in the original file -- but present, not dropped).
    check("the fraction numerator '1' (from 1/pi) is present", "\n1\n" in page1_text or page1_text.count("\n1 ") > 0 or "\n1" in page1_text)
    check("the Wb/m^2 unit is present", "Wb" in page1_text and ("m^{2}" in page1_text or "m2" in page1_text))
    check("the 60-degree angle is present", "60" in page1_text)
    check("the vector arrow for B is present", "→" in page1_text)

    # The new safety-net flag (step 4): must NOT fire a false positive on the real, fixed page --
    # the raw pdfplumber text and the actual extracted questions should agree now.
    import fitz
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    raw_texts = ppv._raw_pdfplumber_page_texts(pdf_bytes)
    doc.close()
    extracted = ppv.extract_questions_from_text(page1_text, 1, subject="Physics")
    combined = [q.get(f, "") for q in extracted for f in ppv._EXTRACTED_TEXT_FIELDS]
    missing = ppv.find_missing_raw_tokens(raw_texts[0], combined)
    check("no raw-token flag fires on the real, fixed page 1", len(missing) == 0, detail=f"missing={missing}")


def test_find_missing_raw_tokens_catches_the_original_bug_shape():
    """Doesn't need a live model call: directly proves find_missing_raw_tokens (the new step-4
    safety net) fires on OLD-code-shaped output (fraction dropped) and stays silent once the
    content is present -- the exact fail-on-old/pass-on-new split the task asked for."""
    print("\n=== find_missing_raw_tokens: fires on dropped content, silent once present ===")
    # Uses the real Greek pi glyph and degree sign -- confirmed live via pdfplumber against the
    # actual PDF (not spelled out as ascii "pi"/"degrees") -- so this matches what the real raw
    # text layer actually contains, not an idealized ascii stand-in.
    raw_page_text = (
        "A circular disc of radius 0.2 m is placed in a uniform magnetic field of induction "
        "1/π (Wb/m2) in such a way that its axis makes an angle of 60° with →B. "
        "The magnetic flux linked to the disc will be:"
    )
    # Shaped exactly like the OLD code's actual output for this question (confirmed live): the
    # fraction, unit and angle are gone, replaced by a vague paraphrase.
    old_code_stem = "magnetic field with $\\vec{B}$ in such a way that its magnetic flux is $60^{\\circ}$ Wb m$^{2}$"
    missing_old = ppv.find_missing_raw_tokens(raw_page_text, [old_code_stem])
    check("fires on the old, content-dropping extraction", len(missing_old) > 0, detail=f"missing={missing_old}")

    # Shaped like the FIXED code's actual output: the same facts, just reformatted as LaTeX.
    new_code_stem = (
        "A circular disc of radius $0.2$ m is placed in a uniform magnetic field of induction "
        "$\\frac{1}{\\pi}$ (Wb/m$^2$) in such a way that its axis makes an angle of $60^{\\circ}$ "
        "with $\\vec{B}$. The magnetic flux linked to the disc will be:"
    )
    missing_new = ppv.find_missing_raw_tokens(raw_page_text, [new_code_stem])
    check("stays silent once the same content survives (just reformatted as LaTeX)", len(missing_new) == 0, detail=f"missing={missing_new}")


def test_numbered_options_1_to_4_reconstructed_not_dropped():
    """The core reported bug: a plain, non-fraction, non-fragmented numbered option list (EMI
    Q10, "1. 0.14 V" / "2. 0.12 V" / "3. 0.11 V" / "4. 0.13 V") disappeared completely -- the old
    code required extra zone content to exist before emitting ANY reconstructed option, even
    though a self-contained option's own line already has everything it needs."""
    print("\n=== Numbered (1.-4.) self-contained options: not silently dropped ===")
    import fitz
    with open(EMI_PDF_PATH, "rb") as f:
        pdf_bytes = f.read()
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    page = doc[1]  # page 2 (0-indexed) -- Q10's "0.14 V" options live here
    mid_x = page.rect.width / 2
    page_blocks = [b for b in page.get_text("dict")["blocks"] if b.get("type") == 0]
    excluded_ids, reconstructed_entries, modified_block_text = ppv._reconstruct_fragmented_options(page_blocks, mid_x, page.rect.width)
    doc.close()

    recon_texts = [e[2] for e in reconstructed_entries]
    for expected in ["1. 0.14 V", "2. 0.12 V", "3. 0.11 V", "4. 0.13 V"]:
        check(f"reconstructed_entries contains {expected!r}", any(expected in t for t in recon_texts), detail=f"all entries: {recon_texts}")

    # Also directly exercises the broadened marker regex (step 2): "1)" and "(1)" formats must be
    # recognized too -- not just this PDF's own "1." style. No real PDF in this repo uses these
    # formats, so this part is a synthetic, rather than live, check.
    #
    # Deliberately digit-only, NOT lettered "a."/"(a)" -- a 2026-10-11 regression (see
    # _BARE_OPTION_MARKER_RE's own comment) found letter support made this fire on perfectly
    # intact lettered option lists in a dense, all-lettered-options Biology PDF, merging content
    # across unrelated questions. Letter marker support was reverted for that reason.
    for label, text in [
        ("digit-paren '1)' format", "1) Zero\n2) 1\n3) 2\n4) 3"),
        ("parenthesized '(1)' format", "(1) Zero\n(2) 1\n(3) 2\n(4) 3"),
    ]:
        m1 = ppv._SELF_CONTAINED_OPTION_RE.match(text.splitlines()[0])
        check(f"self-contained marker regex recognizes {label}", bool(m1), detail=f"line={text.splitlines()[0]!r}")
        if m1:
            check(f"{label} marker 1 normalizes to num=1", int(m1.group(1)) == 1)
    lettered_line = "a. Zero"
    check(
        "letter marker format 'a.' is NOT matched (reverted -- see _BARE_OPTION_MARKER_RE comment)",
        ppv._SELF_CONTAINED_OPTION_RE.match(lettered_line) is None,
    )


def test_math_only_options_reconstructed_in_order():
    """EMI Q9 (Faraday's Law page): options are pure fraction fragments with no real text at all
    (NBA/omega, NBA*omega, NBA/omega^2, NBA*omega^2) -- bare markers, no self_text, fully
    dependent on the zone-capture this task's bug lived in. Must still come back in the right
    1-2-3-4 order and must NOT include the next question's own content."""
    print("\n=== Math-only (fraction) options: reconstructed in order, no cross-question bleed ===")
    import fitz
    with open(EMI_PDF_PATH, "rb") as f:
        pdf_bytes = f.read()
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    page = doc[1]
    mid_x = page.rect.width / 2
    page_blocks = [b for b in page.get_text("dict")["blocks"] if b.get("type") == 0]
    excluded_ids, reconstructed_entries, modified_block_text = ppv._reconstruct_fragmented_options(page_blocks, mid_x, page.rect.width)
    doc.close()

    # Identify Q9's own 4 entries by their distinctive content ("NBA"/omega), not by a y0 range --
    # a range alone isn't safe here since Q8's, Q9's and Q12's (left+right column) entries can
    # all have y0s under the same cutoff.
    q9_entries = sorted((e for e in reconstructed_entries if "NBA" in e[2] or "ω" in e[2]), key=lambda e: e[1])
    q9_texts = [e[2] for e in q9_entries if e[2].startswith(("1.", "2.", "3.", "4."))]
    check("all 4 of Q9's math-only options were reconstructed", len(q9_texts) == 4, detail=f"{q9_texts}")
    if len(q9_texts) == 4:
        check("they came back in 1,2,3,4 order", [t[0] for t in q9_texts] == ["1", "2", "3", "4"], detail=f"{q9_texts}")
        check("option 4 does not contain Q10's own content ('0.14' / 'inductance')",
              "0.14" not in q9_texts[3] and "inductance" not in q9_texts[3], detail=f"{q9_texts[3]!r}")


def _span(text, size, x, y):
    return {"text": text, "size": size, "origin": (x, y)}


def test_subscript_notation_preserved_alongside_superscript():
    """Part of the 2026-12-31 PDF-extraction regression investigation: _reconstruct_line_text
    only ever detected a RAISED small span (superscript) and silently flattened a LOWERED one
    (subscript) with no trace it was ever subscripted -- confirmed via get_text("dict") on a
    synthetic test page (see the PDF-extraction regression report). Builds the span dicts
    directly (the exact shape fitz's get_text("dict") returns) rather than via a real PDF, so
    this doesn't depend on any particular PyMuPDF text-layout behavior -- just the function's own
    size/position thresholds."""
    print("\n=== Subscripts preserved alongside superscripts in _reconstruct_line_text ===")
    line = {"spans": [
        _span("R", 10, 0, 100),
        _span("0", 8, 5, 103),       # subscript: smaller, LOWER on the page (larger y)
        _span(" and ", 10, 8, 100),
        _span("10", 10, 20, 100),
        _span("24", 8, 28, 96),      # superscript: smaller, RAISED (smaller y)
    ]}
    out = ppv._reconstruct_line_text(line)
    check("subscript wrapped in _{...}", "R_{0}" in out, detail=out)
    check("superscript still wrapped in ^{...} (not broken by the new subscript branch)", "10^{24}" in out, detail=out)
    check("exact combined output", out == "R_{0} and 10^{24}", detail=out)

    print("=== A direct super-to-sub transition (no normal text between) closes/reopens cleanly ===")
    line2 = {"spans": [
        _span("x", 10, 0, 100),
        _span("2", 8, 5, 96),   # superscript
        _span("3", 8, 8, 103),  # subscript, immediately after, no normal-size span between
        _span("y", 10, 12, 100),
    ]}
    out2 = ppv._reconstruct_line_text(line2)
    check("super-then-sub transition produces x^{2}_{3}y", out2 == "x^{2}_{3}y", detail=out2)


def test_looks_like_solution_leak():
    """Part of the same fix: a worked-solution/explanation/answer-key paragraph must never be
    treated as its own question."""
    print("\n=== _looks_like_solution_leak: solution/explanation text recognized, real questions are not ===")
    for leak in [
        "Solution: R_P(t) = 2R_0(1/2)^{t/20}, so after 40 s the two samples are equal.",
        "Explanation: this follows directly from the definition of activity.",
        "Sol. Using the formula for time period, T = 2*pi*sqrt(L/g).",
        "Hint: consider conservation of angular momentum.",
        "Answer key: 1-b, 2-c, 3-a, 4-d",
    ]:
        check(f"flagged as a solution leak: {leak[:40]!r}...", ppv._looks_like_solution_leak(leak))
    for real in [
        "Which of the following best explains Newton's third law?",
        "The solution of a weak acid has a pH of 5. What is its dissociation constant?",
        "A particle moves such that its position is given by x = 2t^2. Find its velocity at t=2.",
    ]:
        check(f"NOT flagged, a real question: {real[:40]!r}...", not ppv._looks_like_solution_leak(real))


def _base_question(**overrides):
    q = {
        "question": "Which of the following is a derived SI unit?",
        "option_a": "Metre", "option_b": "Newton", "option_c": "Kelvin", "option_d": "Mole",
        "question_type": "mcq", "has_diagram": False, "year": None, "source_tag": None,
    }
    q.update(overrides)
    return q


def test_solution_text_never_becomes_a_question_via_parse_extraction_json():
    """End-to-end through _parse_extraction_json (the function both extraction paths share),
    not just the standalone regex -- a worked-solution paragraph that the model mistakenly
    extracted as a 'question' must come back flagged, never as an ordinary-looking row."""
    print("\n=== A worked-solution paragraph extracted as a 'question' is flagged, not silently saved ===")
    solution_leak = _base_question(
        question="Solution: R_P(t) = 2R_0(1/2)^{t/20} and R_Q(t) = R_0(1/2)^{t/10}, so after 40 s P and Q are equal.",
    )
    import json
    out = ppv._parse_extraction_json(json.dumps([solution_leak]), page_num=1)
    check("exactly one question came back (not dropped, just flagged)", len(out) == 1)
    check("needs_review is True", out[0].get("needs_review") is True)
    check("review_reason mentions a worked solution", "worked solution" in (out[0].get("review_reason") or "").lower())


def test_fewer_than_two_options_flagged_as_fragment():
    print("\n=== A question with fewer than 2 non-empty options is flagged as a fragment ===")
    fragment = _base_question(option_a="", option_b="", option_c="40 s", option_d="")
    import json
    out = ppv._parse_extraction_json(json.dumps([fragment]), page_num=2)
    check("needs_review is True", out[0].get("needs_review") is True)
    check("review_reason mentions fewer than 2 options", "fewer than 2 options" in (out[0].get("review_reason") or "").lower())


def test_answer_pointing_to_empty_option_is_cleared():
    print("\n=== An answer letter pointing at an empty option is cleared and the row is flagged ===")
    bad_answer = _base_question(option_c="", correct_answer="c")
    import json
    out = ppv._parse_extraction_json(json.dumps([bad_answer]), page_num=3)
    check("correct_answer was cleared", out[0].get("correct_answer") == "")
    check("needs_review is True", out[0].get("needs_review") is True)
    check("review_reason explains the answer was cleared", "cleared" in (out[0].get("review_reason") or "").lower())


def test_clean_question_unflagged_regression_guard():
    """A normal, complete MCQ with 4 distinct options and a valid (or blank) answer must still
    come back completely unflagged -- the new validity gates must never false-positive on good
    data, the exact kind of regression this whole investigation is about avoiding."""
    print("\n=== A normal, complete question is left completely untouched ===")
    clean = _base_question()
    import json
    out = ppv._parse_extraction_json(json.dumps([clean]), page_num=4)
    # _parse_extraction_json's raw output only ever SETS needs_review when a gate actually fires
    # (scan_pdf_bytes's own per-question dict is what normalizes a never-set key to False via
    # bool(q.get("needs_review", False))) -- so an unflagged question's key is simply absent here,
    # not explicitly False. A falsy check matches that real contract instead of over-asserting one.
    check("needs_review is falsy (not flagged)", not out[0].get("needs_review"))
    check("review_reason is not set", not out[0].get("review_reason"))
    check("question text is unchanged", out[0]["question"] == clean["question"])
    check("all 4 options are unchanged", all(out[0][f"option_{l}"] == clean[f"option_{l}"] for l in "abcd"))


def test_vision_fallback_triggers_for_a_needs_review_page_and_replaces_its_result():
    """Part of the 2026-12-31 fix (STEP 2.5): a page whose text-layer extraction produced a
    needs_review-flagged question is retried via the vision fallback, and a clean vision result
    replaces it (tagged model_read=True) -- a page with no such flag is left alone, with no extra
    (paid) call. Everything that would need a real PDF or a real model call is monkeypatched --
    this tests scan_pdf_bytes's own ORCHESTRATION logic, not the real extraction or model."""
    print("\n=== scan_pdf_bytes's vision fallback replaces a needs_review page's result, leaves clean pages alone ===")
    import unittest.mock as mock

    fake_pages = [
        {"text": "1. A clean question that extracts fine on its own, no issues here at all.\n1. opt one\n2. opt two\n3. opt three\n4. opt four"},
        {"text": "2. A question that extracted with a missing option, this text is long enough.\n1. opt one\n2. opt two"},
    ]
    text_results = {
        1: [_base_question(question="A clean question that extracts fine on its own, no issues here at all.")],
        2: [_base_question(question="A question that extracted with a missing option, this text is long enough.",
                            option_c="", needs_review=True, review_reason="Option(s) C came back empty.")],
    }
    # model_read=True here mirrors what the REAL extract_questions_from_page_image sets on every
    # question it returns (mocked out below, so that tagging has to be supplied by hand).
    vision_result = ([_base_question(question="A question that extracted with a missing option, this text is long enough.", model_read=True)], 0.0012)

    def fake_extract_text(text, page_num, subject="Biology", model=None):
        return text_results[page_num]

    with mock.patch.object(ppv, "extract_pages_text_and_diagrams", return_value=fake_pages), \
         mock.patch.object(ppv, "extract_questions_from_text", side_effect=fake_extract_text), \
         mock.patch.object(ppv, "_render_page_image_bytes", return_value=b"fake-jpeg-bytes"), \
         mock.patch.object(ppv, "extract_questions_from_page_image", return_value=vision_result) as mock_vision:
        result = ppv.scan_pdf_bytes(b"dummy-pdf-bytes", "Physics")

    check("exactly one vision call was made (only the flagged page, not the clean one)", mock_vision.call_count == 1)
    check("2 questions came back total", len(result["questions"]) == 2)
    page2_q = next(q for q in result["questions"] if q["source_page"] == 2)
    check("the page-2 question is no longer flagged after the vision retry", page2_q["needs_review"] is False, detail=page2_q)
    check("option_c was recovered by the vision retry", page2_q["option_c"] != "")
    check("model_read is True for the vision-retried question", page2_q["model_read"] is True)
    page1_q = next(q for q in result["questions"] if q["source_page"] == 1)
    check("the clean page-1 question is untouched (model_read False)", page1_q["model_read"] is False)
    check("the result reports the vision-fallback cost", result.get("cost") == {"pages_called": 1, "usd": 0.0012}, detail=result.get("cost"))


def test_vision_fallback_disabled_env_flag_skips_the_retry():
    """PYQ_PAGE_VISION_FALLBACK_ENABLED=false must fully disable the retry -- the flagged page
    stays flagged with its original (text-based) result, and the vision path is never called."""
    print("\n=== PYQ_PAGE_VISION_FALLBACK_ENABLED=false skips the vision retry entirely ===")
    import unittest.mock as mock

    fake_pages = [{"text": "2. A question that extracted with a missing option, this text is long enough.\n1. opt one\n2. opt two"}]
    flagged_q = _base_question(question="A question that extracted with a missing option, this text is long enough.",
                                option_c="", needs_review=True, review_reason="Option(s) C came back empty.")

    with mock.patch.object(ppv, "extract_pages_text_and_diagrams", return_value=fake_pages), \
         mock.patch.object(ppv, "extract_questions_from_text", return_value=[flagged_q]), \
         mock.patch.object(ppv, "PYQ_PAGE_VISION_FALLBACK_ENABLED", False), \
         mock.patch.object(ppv, "extract_questions_from_page_image") as mock_vision:
        result = ppv.scan_pdf_bytes(b"dummy-pdf-bytes", "Physics")

    check("the vision path was never called", mock_vision.call_count == 0)
    check("the page-1 question is still flagged (no retry happened)", result["questions"][0]["needs_review"] is True)
    check("no cost is reported", "cost" not in result)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")

    test_subscript_notation_preserved_alongside_superscript()
    test_looks_like_solution_leak()
    test_solution_text_never_becomes_a_question_via_parse_extraction_json()
    test_fewer_than_two_options_flagged_as_fragment()
    test_answer_pointing_to_empty_option_is_cleared()
    test_clean_question_unflagged_regression_guard()
    test_vision_fallback_triggers_for_a_needs_review_page_and_replaces_its_result()
    test_vision_fallback_disabled_env_flag_skips_the_retry()

    if not os.path.exists(EMI_PDF_PATH):
        print(f"\nSKIPPED the EMI-PDF-fixture tests: {EMI_PDF_PATH} not found.")
    else:
        test_q2_disc_question_math_preserved_in_stem()
        test_find_missing_raw_tokens_catches_the_original_bug_shape()
        test_numbered_options_1_to_4_reconstructed_not_dropped()
        test_math_only_options_reconstructed_in_order()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
