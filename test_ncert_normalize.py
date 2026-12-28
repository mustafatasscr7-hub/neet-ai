"""Unit tests for ncert_clean_manual.normalize_text/normalize_ws_quotes: the cross-platform text
normalizer shared by the PDF-extraction pipeline (ncert_ingest_core.py), the manual-paste CLI
(ncert_clean_manual.py itself) and the admin page's paste/edit endpoints (server.py). Every sample
string below is invented for this test -- none of it is real NCERT book text.

Covers the Windows-vs-Mac divergences this normalizer exists to close: invisible marks a
clipboard/PDF library can inject inconsistently (NBSP/narrow NBSP, zero-width space/joiners, the
BOM, soft hyphen), presentation-form ligatures, CRLF vs LF line endings, decomposed vs precomposed
Unicode accents, and tabs/doubled spaces -- while staying conservative: real words, numbers and
meaningful single spaces must never change, and (a real regression caught while writing this fix,
see test_admin_ncert_content.py's byte-identical figure-line test) a hand-typed quote or dash must
survive untouched through normalize_text, even though normalize_ws_quotes still folds those for
the PDF-extraction/verify path as before.

Run with: python test_ncert_normalize.py
Plain pass/fail harness like test_ncert_ingest.py.
"""
import sys
import tempfile
import unicodedata
from pathlib import Path

import ncert_clean_manual as cm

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


def test_nbsp_and_narrow_nbsp_collapse():
    s = "widget count total"  # NBSP, narrow NBSP
    check("NBSP and narrow NBSP become a single plain space",
          cm.normalize_text(s) == "widget count total", repr(cm.normalize_text(s)))


def test_zero_width_and_bom_removed():
    s = "wid​get‌count‍total﻿done⁠end"
    out = cm.normalize_text(s)
    check("zero-width space/ZWNJ/ZWJ/BOM/word-joiner all removed, no stray space introduced",
          out == "widgetcounttotaldoneend", repr(out))


def test_soft_hyphen_removed():
    s = "wid­get"
    check("soft hyphen is removed, not turned into a visible hyphen",
          cm.normalize_text(s) == "widget", repr(cm.normalize_text(s)))


def test_ligatures_expanded():
    s = "ﬀish ﬁsh ﬂag ﬃeld ﬄag"  # ﬀish ﬁsh ﬂag ﬃeld ﬄag
    check("ff/fi/fl/ffi/ffl ligatures expand to plain letters",
          cm.normalize_text(s) == "ffish fish flag ffield fflag", repr(cm.normalize_text(s)))


def test_tabs_and_repeated_spaces_collapse():
    s = "widget\t\tcount   total"
    check("tabs and repeated spaces collapse to one space",
          cm.normalize_text(s) == "widget count total", repr(cm.normalize_text(s)))


def test_crlf_cr_lf_all_identical():
    crlf = "widget one\r\ncount two\r\ntotal three"
    cr = "widget one\rcount two\rtotal three"
    lf = "widget one\ncount two\ntotal three"
    out_crlf, out_cr, out_lf = cm.normalize_text(crlf), cm.normalize_text(cr), cm.normalize_text(lf)
    check("CRLF, lone CR and LF input all normalize to the exact same output",
          out_crlf == out_cr == out_lf == "widget one\ncount two\ntotal three",
          (repr(out_crlf), repr(out_cr), repr(out_lf)))


def test_nfc_composition_identical():
    precomposed = "café"            # e with acute, one codepoint
    decomposed = "café"            # e + combining acute, two codepoints
    check("decomposed and precomposed accented input normalize to the same string",
          cm.normalize_text(precomposed) == cm.normalize_text(decomposed) == precomposed)
    check("the normalized form is itself precomposed (NFC)",
          unicodedata.normalize("NFC", cm.normalize_text(decomposed)) == cm.normalize_text(decomposed))


def test_conservative_on_plain_text():
    s = "Widget 42 costs $3.50 and has a 2.5x multiplier."
    check("ordinary words, numbers, decimals and a single meaningful space are untouched",
          cm.normalize_text(s) == s, repr(cm.normalize_text(s)))


def test_collapse_newlines_flag():
    s = "Heading line\n\nBody line one.\nBody line two."
    check("collapse_newlines=True flattens to one line (for headings/titles)",
          cm.normalize_text(s, collapse_newlines=True) == "Heading line Body line one. Body line two.")
    check("collapse_newlines=False (default) preserves paragraph breaks",
          cm.normalize_text(s) == "Heading line\n\nBody line one.\nBody line two.")


def test_default_does_not_collapse_blank_line_runs_below_three():
    s = "Para one.\n\nPara two."
    check("a single blank line between paragraphs is preserved, not collapsed",
          cm.normalize_text(s) == "Para one.\n\nPara two.")
    s2 = "Para one.\n\n\n\nPara two."
    check("a run of blank lines is capped at one blank line",
          cm.normalize_text(s2) == "Para one.\n\nPara two.")


def test_normalize_ws_quotes_still_folds_quotes_and_dashes():
    s = "It’s an “example” – a widget — count."
    check("normalize_ws_quotes (PDF-extraction/verify path) still folds curly quotes and dashes",
          cm.normalize_ws_quotes(s) == "It's an \"example\" - a widget - count.",
          repr(cm.normalize_ws_quotes(s)))


def test_normalize_text_leaves_quotes_and_dashes_alone():
    # The admin page's hand-typed/edit path (server.py) calls normalize_text directly, never
    # normalize_ws_quotes -- a deliberately typed en dash or curly quote in a hand-added figure
    # line must come back byte-identical (see test_admin_ncert_content.py's
    # test_apply_stateless_preserves_figure_line_symbols_byte_identical).
    s = "Widget A–B “variant”, count—total."
    check("normalize_text never touches quote or dash characters",
          cm.normalize_text(s) == s, repr(cm.normalize_text(s)))


def test_empty_and_none_like_input():
    check("empty string stays empty", cm.normalize_text("") == "")


def test_bom_prefixed_file_reads_clean_with_utf8_sig():
    # Reproduces the one concrete Mac-works/Windows-doesn't repro found while investigating this
    # bug: a text file saved as UTF-8 WITH a BOM (the common default for a new file saved from
    # Notepad or redirected on Windows; Mac editors typically do not add one) leaves a literal
    # U+FEFF at the start of the string when read with encoding="utf-8", but not with
    # "utf-8-sig" -- the fix applied to ncert_clean_manual.py's and load_ncert_sections.py's own
    # file reads.
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "sample.txt"
        p.write_bytes(b"\xef\xbb\xbf" + "Widget count total".encode("utf-8"))
        check("plain utf-8 read leaves the BOM as a literal character (the bug, reproduced)",
              p.read_text(encoding="utf-8").startswith("﻿"))
        check("utf-8-sig read strips the BOM (the fix)",
              p.read_text(encoding="utf-8-sig") == "Widget count total")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_nbsp_and_narrow_nbsp_collapse()
    test_zero_width_and_bom_removed()
    test_soft_hyphen_removed()
    test_ligatures_expanded()
    test_tabs_and_repeated_spaces_collapse()
    test_crlf_cr_lf_all_identical()
    test_nfc_composition_identical()
    test_conservative_on_plain_text()
    test_collapse_newlines_flag()
    test_default_does_not_collapse_blank_line_runs_below_three()
    test_normalize_ws_quotes_still_folds_quotes_and_dashes()
    test_normalize_text_leaves_quotes_and_dashes_alone()
    test_empty_and_none_like_input()
    test_bom_prefixed_file_reads_clean_with_utf8_sig()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
