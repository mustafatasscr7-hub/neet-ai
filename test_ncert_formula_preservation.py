"""Unit tests for the formula-preserving NCERT PDF extraction added to ncert_ingest_core.py
(subscript/superscript digits and charge signs rebuilt from font-size/baseline geometry, a small
ASCII whitelist for already-flattened common formulas) and the matching normalization added to
server.py's "From NCERT" quote verifier (_normalize_ncert_quote_text / _locate_source_span).

Fully offline. Every PDF is a small synthetic one built in-process with PyMuPDF (no network, no
model calls). Only synthetic text is used anywhere in this file, including in printed output --
never real NCERT chapter text.

Run with: python test_ncert_formula_preservation.py
Plain pass/fail harness, same style as test_ncert_verify.py.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fitz

import ncert_ingest_core as core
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
    """Same pytest-visibility gap as test_answer_quality_fixes.py/test_no_service_key_bearer.py --
    without this, pytest reports every test_* function here as PASSED regardless of what
    check() recorded, since none of them use a bare assert."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


def insert_run(page, x, y, text, fontsize, fontname="helv"):
    """Inserts one run of text at (x, y) and returns the x position right after it, so a sentence
    can be built up out of several runs at different sizes/baselines (simulating a real inline
    subscript/superscript) while staying visually contiguous."""
    page.insert_text((x, y), text, fontsize=fontsize, fontname=fontname)
    return x + fitz.get_text_length(text, fontsize=fontsize, fontname=fontname)


def one_page_pdf(build):
    doc = fitz.open()
    page = doc.new_page()
    build(page)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def chapter_pdf(build_body, heading_count=3, page_width=2000):
    """A minimal chapter shell (CHAPTER n / TITLE / numbered headings) around whatever body
    `build_body` inserts, so process_chapter_pdf_bytes's own section-splitting/heading-detection
    runs the normal way instead of being rejected for having too few headings. A wide page keeps
    a manually x-advanced multi-run sentence on one physical line instead of silently clipping
    past the page edge -- same reason test_ncert_verify.py's own one_section_pdf uses one."""
    doc = fitz.open()
    page = doc.new_page(width=page_width)
    y = 72
    page.insert_text((72, y), "CHAPTER 1", fontsize=11); y += 20
    page.insert_text((72, y), "SYNTHETIC FORMULA CHAPTER", fontsize=11); y += 20
    for i in range(1, heading_count + 1):
        page.insert_text((72, y), f"1.{i} Section Heading Number {i}", fontsize=11); y += 20
        if i == 1:
            y = build_body(page, y)
        else:
            page.insert_text((72, y), f"This is the plain filler text of section {i}, and the content of it is ordinary and plain.", fontsize=11)
            y += 20
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


# ---------------- 1. Subscript/superscript digits and charge signs convert ----------------

def test_subscript_superscript_convert():
    print("\n1. true geometric subscript/superscript digits and charge signs convert to Unicode")

    def build(page):
        x, y = 72, 100
        x = insert_run(page, x, y, "Water is H", 11)
        x = insert_run(page, x, y + 2.5, "2", 7)       # subscript
        x = insert_run(page, x, y, "O and carbon dioxide is CO", 11)
        x = insert_run(page, x, y + 2.5, "2", 7)       # subscript
        x = insert_run(page, x, y, ". Calcium ion is Ca", 11)
        x = insert_run(page, x, y - 2.5, "2", 7)       # superscript
        x = insert_run(page, x, y - 2.5, "+", 7)       # superscript charge, same run
        x = insert_run(page, x, y, ". There are 6 molecules of water today.", 11)

    pdf_bytes = one_page_pdf(build)
    doc, pages, ok = core.extract_pages_text_from_bytes(pdf_bytes)
    doc.close()
    text = pages[0]
    check("page's own structural self-check passed (conversion actually ran)", ok == [True])
    check("H2O became H₂O", "H₂O" in text)
    check("CO2 became CO₂", "CO₂" in text)
    check("Ca2+ became Ca²⁺ (superscript 2 and + merged into one run)", "Ca²⁺" in text)
    check("ordinary body-sized '6' in '6 molecules' is untouched", "6 molecules" in text)
    check("no stray plain ASCII '2' leaked from a converted span", "H2O" not in text and "CO2" not in text)


# ---------------- 2. Ordinary numbers, page numbers, running headers are never touched ----------------

def test_ordinary_numbers_and_headers_untouched():
    print("\n2. an ordinary same-baseline number and a smaller same-baseline running header are left alone")

    def build(page):
        # Running header: smaller font, own block, far from any body-sized neighbour.
        page.insert_text((400, 50), "CH 2 PG 18", fontsize=8, fontname="helv")
        # Body sentence: an ordinary inline number, same size/baseline as the rest of the line.
        page.insert_text((72, 120), "There are 2 main types of plastids in a typical plant cell.", fontsize=11, fontname="helv")

    pdf_bytes = one_page_pdf(build)
    doc, pages, ok = core.extract_pages_text_from_bytes(pdf_bytes)
    doc.close()
    text = pages[0]
    check("structural self-check still passes", ok == [True])
    check("running header's own number is untouched (no local body-sized reference)", "CH 2 PG 18" in text)
    check("ordinary inline '2' (same size/baseline as its sentence) is untouched", "There are 2 main types" in text)


# ---------------- 3. Conservative ASCII whitelist for already-flattened formulas ----------------

def test_ascii_whitelist_on_flattened_text():
    print("\n3. a small whitelist converts common flattened ASCII formulas, narrowly, without false positives")

    def build(page):
        page.insert_text((72, 100),
                          "Glucose C6H12O6 reacts with O2 to release CO2 and H2O plus energy.",
                          fontsize=11, fontname="helv")
        page.insert_text((72, 120),
                          "A CH2OH group is not glucose and must not be touched by this pass.",
                          fontsize=11, fontname="helv")

    pdf_bytes = one_page_pdf(build)
    doc, pages, ok = core.extract_pages_text_from_bytes(pdf_bytes)
    doc.close()
    text = pages[0]
    check("C6H12O6 -> C₆H₁₂O₆", "C₆H₁₂O₆" in text)
    check("O2 -> O₂", "O₂" in text)
    check("CO2 -> CO₂", "CO₂" in text)
    check("H2O -> H₂O", "H₂O" in text)
    check("CH2OH is NOT touched (H2O is not a whole token there)", "CH2OH" in text)
    check("no partial corruption of the second sentence otherwise", "is not glucose and must not be touched" in text)


# ---------------- 4. Text outside any formula is byte-identical to the old plain extraction ----------------

def test_non_formula_text_unchanged():
    print("\n4. a page with nothing to convert extracts byte-identical to plain page.get_text()")

    def build(page):
        y = 72
        for line in [
            "CHAPTER 1", "THE LIVING WORLD", "1.1 Diversity In The Living World",
            "How wonderful is the living world and the wide range of living types that are found.",
            "1.2 Taxonomic Categories",
            "Taxonomic categories such as kingdom phylum class order family genus and species exist.",
        ]:
            page.insert_text((72, y), line, fontsize=11, fontname="helv")
            y += 18

    pdf_bytes = one_page_pdf(build)
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    plain = doc[0].get_text()
    doc.close()

    doc2, pages, ok = core.extract_pages_text_from_bytes(pdf_bytes)
    doc2.close()
    check("structural self-check passes", ok == [True])
    check("converted output is byte-identical to plain get_text() when nothing qualifies", pages[0] == plain,
          detail=f"{pages[0]!r} != {plain!r}")

    doc3, pages_off, ok_off = core.extract_pages_text_from_bytes(pdf_bytes, convert_formulas=False)
    doc3.close()
    check("convert_formulas=False always matches plain get_text() too", pages_off[0] == plain)
    check("convert_formulas=False reports None (no self-check run)", ok_off == [None])


def test_render_text_blocks_matches_get_text_with_image_and_gap():
    print("\n4b. the dict-walk reconstruction matches page.get_text() even with an image block and a big paragraph gap")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Before an image block.", fontsize=11, fontname="helv")
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20))
    pix.set_rect(pix.irect, (10, 10, 10))
    page.insert_image(fitz.Rect(72, 120, 92, 140), pixmap=pix)
    page.insert_text((72, 300), "After a big vertical gap.", fontsize=11, fontname="helv")
    plain = page.get_text()
    rendered = core._render_text_blocks(page.get_text("dict")["blocks"])
    doc.close()
    check("reconstruction matches plain get_text() across an image block and a large gap", rendered == plain,
          detail=f"{rendered!r} != {plain!r}")


# ---------------- 5. process_chapter_pdf_bytes: dry-run counts, section/heading detection unaffected ----------------

def test_process_chapter_pdf_bytes_formula_counts():
    print("\n5. process_chapter_pdf_bytes reports formula_sections/formula_conversions without disturbing sections")

    def build_with_formula(page, y):
        x = 72
        x = insert_run(page, x, y, "This is the section where the carbon dioxide and the water of the reaction are described: CO", 11)
        x = insert_run(page, x, y + 2.5, "2", 7)
        x = insert_run(page, x, y, " and the water is written as H", 11)
        x = insert_run(page, x, y + 2.5, "2", 7)
        insert_run(page, x, y, "O in the text of the chapter.", 11)
        return y + 20

    def build_plain(page, y):
        page.insert_text((72, y), "This is the section where the content and the subject of the text are described, and the plan of the chapter is simple.", fontsize=11)
        return y + 20

    with_formula = chapter_pdf(build_with_formula)
    plain = chapter_pdf(build_plain)

    r1 = core.process_chapter_pdf_bytes(with_formula)
    r2 = core.process_chapter_pdf_bytes(plain)

    check("formula content introduces no flags beyond its plain control (same validate_chapter outcome)",
          r1["flags"] == r2["flags"], detail=f"{r1['flags']} != {r2['flags']}")
    check("chapter with a formula: formula_sections == 1", r1["formula_sections"] == 1, detail=str(r1["formula_sections"]))
    check("chapter with a formula: formula_conversions == 2 (CO2 and H2O)", r1["formula_conversions"] == 2, detail=str(r1["formula_conversions"]))
    check("chapter with a formula: no pages fell back unverified", r1["formula_pages_unverified"] == 0)
    check("plain control chapter: formula_sections == 0", r2["formula_sections"] == 0)
    check("plain control chapter: formula_conversions == 0", r2["formula_conversions"] == 0)
    check("same section_count between the formula chapter and its plain control",
          r1["section_count"] == r2["section_count"] == 3)
    check("same headings recovered in both (formula content doesn't disturb heading detection)",
          [s["heading"] for s in r1["sections"]] == [s["heading"] for s in r2["sections"]])
    check("chapter_num/chapter_title unaffected by formula content",
          (r1["chapter_num"], r1["chapter_title"]) == (r2["chapter_num"], r2["chapter_title"]))


# ---------------- 6. convert_formula_spans_in_block: direct unit test, run-counting ----------------

def _span(text, size, x, y):
    return {"text": text, "size": size, "origin": (x, y), "bbox": (x, y - size, x + size * len(text), y)}


def test_convert_formula_spans_in_block_run_counting():
    print("\n6. convert_formula_spans_in_block: adjacent same-direction spans count as one run")
    block = {"lines": [{"spans": [
        _span("Mg", 11.0, 72.0, 100.0),
        _span("1", 7.0, 90.0, 102.5),   # subscript digit
        _span("2", 7.0, 95.0, 102.5),   # subscript digit, same run
        _span(" is not a real ion but exercises two-span runs.", 11.0, 100.0, 100.0),
    ]}]}
    conversions = core.convert_formula_spans_in_block(block)
    spans = block["lines"][0]["spans"]
    check("exactly one converted run counted for two adjacent subscript spans", conversions == 1, detail=str(conversions))
    check("first subscript span converted", spans[1]["text"] == "₁")
    check("second subscript span converted", spans[2]["text"] == "₂")
    check("surrounding body text untouched", spans[0]["text"] == "Mg" and spans[3]["text"].startswith(" is not"))


def test_convert_formula_spans_in_block_skips_unmappable_letters():
    print("\n6b. a smaller/offset span that is NOT purely digits/signs is left completely alone")
    block = {"lines": [{"spans": [
        _span("x", 11.0, 72.0, 100.0),
        _span("n", 7.0, 80.0, 97.5),    # exponent-shaped but a letter -- no safe Unicode mapping
        _span(" remains an unconverted exponent letter.", 11.0, 85.0, 100.0),
    ]}]}
    conversions = core.convert_formula_spans_in_block(block)
    check("no conversion attempted on a letter exponent", conversions == 0)
    check("the letter span's text is unchanged", block["lines"][0]["spans"][1]["text"] == "n")


def test_convert_formula_spans_in_block_no_body_reference_is_a_noop():
    print("\n6c. a block with ONLY small-sized spans (no body-sized reference) converts nothing")
    block = {"lines": [{"spans": [
        _span("2", 7.0, 400.0, 50.0),
        _span("3", 7.0, 410.0, 53.6),
    ]}]}
    conversions = core.convert_formula_spans_in_block(block)
    check("no conversion without a local body-sized reference", conversions == 0)
    check("spans left as literal ASCII", block["lines"][0]["spans"][0]["text"] == "2" and block["lines"][0]["spans"][1]["text"] == "3")


# ---------------- 7. Verifier: ASCII quote matches a Unicode-formula source, shows the real text ----------------

def test_verifier_matches_ascii_quote_to_unicode_formula_source():
    print("\n7. _verify_ncert_quotes: a model's plain-ASCII quote matches a stored Unicode-formula passage")
    source_text = (
        "Photosynthesis uses carbon dioxide and water to make glucose. "
        "Water is H₂O and it combines with CO₂ to eventually form C₆H₁₂O₆ in the chloroplast."
    )
    sections = [{"chapter": "Photosynthesis In Higher Plants", "heading": "6.1 Overview", "text": source_text}]
    raw_block = (
        '"Water is H2O and it combines with CO2 to eventually form C6H12O6 in the chloroplast."'
    )
    shown, dropped = server._verify_ncert_quotes(raw_block, sections)
    check("the ASCII-written quote is accepted (not dropped)", len(shown) == 1 and len(dropped) == 0,
          detail=f"shown={shown} dropped={dropped}")
    if shown:
        check("the quote SHOWN to the student uses the stored text's real Unicode formulas, not the model's ASCII",
              "H₂O" in shown[0]["quote"] and "C₆H₁₂O₆" in shown[0]["quote"])
        check("citation is script-attached to the real section", shown[0]["citation"] == "Photosynthesis In Higher Plants, 6.1 Overview")


def test_verifier_matches_ascii_arrow_to_unicode_arrow_source():
    print("\n7b. _verify_ncert_quotes: a model's ASCII arrow (->) matches a stored real Unicode arrow")
    source_text = (
        "Anaerobic respiration happens inside the cytoplasm of the cell without any oxygen. "
        "Pyruvic acid → ethanol and carbon dioxide during this particular reaction pathway."
    )
    sections = [{"chapter": "Respiration In Plants", "heading": "14.2 Glycolysis", "text": source_text}]
    raw_block = '"Pyruvic acid -> ethanol and carbon dioxide during this particular reaction pathway."'
    shown, dropped = server._verify_ncert_quotes(raw_block, sections)
    check("the ASCII-arrow quote is accepted", len(shown) == 1 and len(dropped) == 0,
          detail=f"shown={shown} dropped={dropped}")
    if shown:
        check("the quote shown keeps the stored text's real Unicode arrow", "→" in shown[0]["quote"])
        check("no literal '->' leaks into the shown (student-facing) quote", "->" not in shown[0]["quote"])


def test_verifier_matches_hyphen_quote_to_unicode_endash_figure_line():
    print("\n7d. _verify_ncert_quotes: a model's plain hyphen matches a stored en-dash figure line")
    source_text = (
        "The following hand-added figure line shows a zwitterion equilibrium step by step. "
        "(A) X–Y ⇌ (B) X–Z in the amino acid structure shown in the figure."
    )
    sections = [{"chapter": "Biomolecules", "heading": "9.1 Overview", "text": source_text}]
    raw_block = '"(A) X-Y <=> (B) X-Z in the amino acid structure shown in the figure."'
    shown, dropped = server._verify_ncert_quotes(raw_block, sections)
    check("the plain-hyphen, ASCII-arrow quote is accepted (not dropped)", len(shown) == 1 and len(dropped) == 0,
          detail=f"shown={shown} dropped={dropped}")
    if shown:
        check("the quote shown keeps the stored text's real en dash, not a plain hyphen",
              "X–Y" in shown[0]["quote"] and "X–Z" in shown[0]["quote"])
        check("the quote shown keeps the stored text's real equilibrium arrow", "⇌" in shown[0]["quote"])


def test_verifier_matches_ascii_quote_to_unicode_dual_half_arrow_source():
    print("\n7e. _verify_ncert_quotes: a model's ASCII '<=>' matches a stored dual-half-arrow (⇄) source")
    source_text = "The reaction X⇄Y is reversible and reaches equilibrium quickly under these conditions."
    sections = [{"chapter": "Equilibrium", "heading": "7.1 Overview", "text": source_text}]
    raw_block = '"The reaction X<=>Y is reversible and reaches equilibrium quickly under these conditions."'
    shown, dropped = server._verify_ncert_quotes(raw_block, sections)
    check("the ASCII '<=>' quote matches the stored dual-half-arrow source", len(shown) == 1 and len(dropped) == 0,
          detail=f"shown={shown} dropped={dropped}")
    if shown:
        check("the quote shown keeps the stored text's real ⇄, not the model's ASCII", "X⇄Y" in shown[0]["quote"])


def test_verifier_still_rejects_a_genuine_near_miss():
    print("\n7c. the new normalization does not loosen the verifier for an actually-wrong quote")
    source_text = "Water is H₂O and nothing else in this sentence at all."
    sections = [{"chapter": "Some Chapter", "heading": "1.1 Intro", "text": source_text}]
    raw_block = '"Water is H3O and nothing else in this sentence at all."'  # wrong formula, not H2O
    shown, dropped = server._verify_ncert_quotes(raw_block, sections)
    check("a genuinely wrong formula (H3O, not H2O) is still rejected", len(shown) == 0 and len(dropped) == 1,
          detail=f"shown={shown} dropped={dropped}")


# ---------------- 7f. New "_{...}"/"^{...}" marker notation (admin-ncert-content.html's paste-an-
# -image feature) survives the quote verifier untouched -- it's already plain ASCII on both
# sides (the stored source and a model's reproduction of it), so neither _normalize_ncert_quote_text
# nor _locate_source_span needs any new mapping for it at all; this just confirms that's actually
# true rather than assuming it. ----------------

def test_verifier_matches_exact_marker_quote_verbatim():
    print("\n7f. _verify_ncert_quotes: a quote containing a '_{...}'/'^{...}' marker matches byte-for-byte, no new mapping needed")
    source_text = (
        "The mole fraction of a solute is defined as x_{A} = (n_{A} / n_{A} + n_{B}) where n_{A} "
        "and n_{B} are the number of moles of solute and solvent respectively in the mixture."
    )
    sections = [{"chapter": "Solutions", "heading": "2.1 Overview", "text": source_text}]
    raw_block = '"x_{A} = (n_{A} / n_{A} + n_{B}) where n_{A} and n_{B} are the number of moles of solute and solvent respectively in the mixture."'
    shown, dropped = server._verify_ncert_quotes(raw_block, sections)
    check("a quote containing the marker verbatim is accepted, not dropped", len(shown) == 1 and len(dropped) == 0,
          detail=f"shown={shown} dropped={dropped}")
    if shown:
        check("the marker survives into the shown (student-facing) quote exactly as stored",
              "x_{A}" in shown[0]["quote"] and "n_{A}" in shown[0]["quote"] and "n_{B}" in shown[0]["quote"])


def test_verifier_marker_case_and_whitespace_still_normalized():
    print("\n7g. a marker quote with different case/whitespace around it still normalizes and matches, same as any other text")
    source_text = (
        "The fraction x_{A} is always written with capital letters inside the braces in this "
        "chapter, for example x_{A} plus x_{B} equals one in every binary mixture discussed here."
    )
    sections = [{"chapter": "Solutions", "heading": "2.2 Mole Fraction", "text": source_text}]
    # Different leading case and extra internal whitespace -- _normalize_ncert_quote_text already
    # lowercases and collapses whitespace for every quote, marker or not; this confirms that path
    # isn't skipped just because the quote happens to contain "_{...}".
    raw_block = '"THE FRACTION x_{A}  IS always written with capital letters inside the braces in this chapter, for example x_{A} plus x_{B} equals one in every binary mixture discussed here."'
    shown, dropped = server._verify_ncert_quotes(raw_block, sections)
    check("case/whitespace differences around a marker are still tolerated", len(shown) == 1 and len(dropped) == 0,
          detail=f"shown={shown} dropped={dropped}")


def test_verifier_marker_mismatch_still_rejected():
    print("\n7h. a marker quote that genuinely changed the subscript letter is still rejected, not loosened")
    source_text = "The mole fraction x_{A} of the solute is always between zero and one in a real mixture."
    sections = [{"chapter": "Solutions", "heading": "2.1 Overview", "text": source_text}]
    raw_block = '"The mole fraction x_{B} of the solute is always between zero and one in a real mixture."'  # wrong letter
    shown, dropped = server._verify_ncert_quotes(raw_block, sections)
    check("a changed marker letter (x_{B} instead of x_{A}) is still rejected, not a false match",
          len(shown) == 0 and len(dropped) == 1, detail=f"shown={shown} dropped={dropped}")


# ---------------- 8. Same-size (text-rise-only) subscript/superscript geometry ----------------
# A PDF subscript/superscript is not always drawn smaller -- some pipelines shift only the
# baseline and leave the font size at the body size. These exercise that path specifically.

def test_same_size_lowered_digit_converts_to_subscript():
    print("\n8. a SAME-SIZE (not reduced), baseline-lowered digit span among real prose converts to subscript")

    def build(page):
        x, y = 72, 100
        x = insert_run(page, x, y, "The formula is written as X", 11)
        x = insert_run(page, x, y + 2.5, "3", 11)  # same size as body, baseline lowered only
        insert_run(page, x, y, "Y in this sentence of the chapter.", 11)

    pdf_bytes = one_page_pdf(build)
    doc, pages, ok = core.extract_pages_text_from_bytes(pdf_bytes)
    doc.close()
    text = pages[0]
    check("page's own structural self-check passed", ok == [True])
    check("same-size lowered '3' became subscript X₃Y", "X₃Y" in text, detail=repr(text))
    check("no stray plain ASCII 'X3Y' leaked", "X3Y" not in text)


def test_same_size_raised_sign_converts_to_superscript():
    print("\n8b. a SAME-SIZE, baseline-raised sign span among real prose converts to superscript")

    def build(page):
        x, y = 72, 100
        x = insert_run(page, x, y, "The ion is written as X", 11)
        x = insert_run(page, x, y - 2.5, "+", 11)  # same size as body, baseline raised only
        insert_run(page, x, y, " and it carries a positive charge in the solution described here.", 11)

    pdf_bytes = one_page_pdf(build)
    doc, pages, ok = core.extract_pages_text_from_bytes(pdf_bytes)
    doc.close()
    text = pages[0]
    check("page's own structural self-check passed", ok == [True])
    check("same-size raised '+' became superscript X⁺", "X⁺" in text, detail=repr(text))
    check("no stray plain ASCII 'X+' leaked", "X+" not in text)


def test_same_size_digit_only_block_still_a_noop():
    print("\n8c. a block made ENTIRELY of same-size digit-only spans (no real prose at all) converts nothing")
    block = {"lines": [{"spans": [
        _span("12", 11.0, 400.0, 50.0),
        _span("34", 11.0, 410.0, 53.0),
    ]}]}
    conversions = core.convert_formula_spans_in_block(block)
    check("no conversion without a real (non-digit) body reference, even at the body's own size", conversions == 0)
    check("spans left as literal ASCII", block["lines"][0]["spans"][0]["text"] == "12" and block["lines"][0]["spans"][1]["text"] == "34")


def test_larger_than_body_digit_on_body_row_not_converted():
    print("\n8d. a genuinely LARGER digit span, baseline-shifted on a body-text row, is NOT converted")

    def build(page):
        x, y = 72, 100
        x = insert_run(page, x, y, "Section ", 11)
        x = insert_run(page, x, y + 3, "2", 16)  # larger than body, not smaller -- must not qualify
        insert_run(page, x, y, " discusses photosynthesis in detail across several pages of the chapter.", 11)

    pdf_bytes = one_page_pdf(build)
    doc, pages, ok = core.extract_pages_text_from_bytes(pdf_bytes)
    doc.close()
    text = pages[0]
    check("page's own structural self-check passed", ok == [True])
    check("the larger '2' is left as plain ASCII, not shrunk into a subscript", "Section 2 discusses" in text,
          detail=repr(text))


def test_same_size_digit_span_with_no_offset_untouched():
    print("\n8e. a SAME-SIZE digit span with NO baseline offset at all stays untouched despite being an eligible size")

    def build(page):
        x, y = 72, 100
        x = insert_run(page, x, y, "See page ", 11)
        x = insert_run(page, x, y, "42", 11)  # separate span, same size, same baseline -- no shift
        insert_run(page, x, y, " for more on this topic in the chapter.", 11)

    pdf_bytes = one_page_pdf(build)
    doc, pages, ok = core.extract_pages_text_from_bytes(pdf_bytes)
    doc.close()
    text = pages[0]
    check("page's own structural self-check passed", ok == [True])
    check("an un-shifted same-size '42' is left exactly as plain ASCII", "See page 42 for more" in text,
          detail=repr(text))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_subscript_superscript_convert()
    test_ordinary_numbers_and_headers_untouched()
    test_ascii_whitelist_on_flattened_text()
    test_non_formula_text_unchanged()
    test_render_text_blocks_matches_get_text_with_image_and_gap()
    test_process_chapter_pdf_bytes_formula_counts()
    test_convert_formula_spans_in_block_run_counting()
    test_convert_formula_spans_in_block_skips_unmappable_letters()
    test_convert_formula_spans_in_block_no_body_reference_is_a_noop()
    test_verifier_matches_ascii_quote_to_unicode_formula_source()
    test_verifier_matches_ascii_arrow_to_unicode_arrow_source()
    test_verifier_matches_hyphen_quote_to_unicode_endash_figure_line()
    test_verifier_matches_ascii_quote_to_unicode_dual_half_arrow_source()
    test_verifier_still_rejects_a_genuine_near_miss()
    test_verifier_matches_exact_marker_quote_verbatim()
    test_verifier_marker_case_and_whitespace_still_normalized()
    test_verifier_marker_mismatch_still_rejected()
    test_same_size_lowered_digit_converts_to_subscript()
    test_same_size_raised_sign_converts_to_superscript()
    test_same_size_digit_only_block_still_a_noop()
    test_larger_than_body_digit_on_body_row_not_converted()
    test_same_size_digit_span_with_no_offset_untouched()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
