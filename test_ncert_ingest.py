"""Unit tests for ncert_ingest.py: the garbled-font check, the skip logic,
and heading detection (bare numbered headings split across PDF text lines).
Fully offline, synthetic text only - no PDFs, no network, no model calls.

Run with: python test_ncert_ingest.py
Plain pass/fail harness like test_ncert_relevance.py.
"""
import sys

import ncert_ingest as ing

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


CLEAN_PARA = (
    "How wonderful is the living world and the wide range of living types "
    "that are found in the forests and the oceans of the earth."
)


def section(heading, text, ordinal):
    return {"heading": heading, "text": text, "word_count": len(text.split()), "ordinal": ordinal}


def test_garbled_font_check():
    good_pages = [CLEAN_PARA] * 3
    flags = ing.validate_chapter("1", "Title", [("heading", "1.1 X"), ("heading", "1.2 Y"), ("heading", "1.3 Z")],
                                  [section("1.1 X", CLEAN_PARA, 0)], good_pages)
    check("clean English text has no garbled-font flag", not any("garbled" in f for f in flags), flags)

    pua_heavy = " " + CLEAN_PARA
    flags = ing.validate_chapter("1", "Title", [("heading", "1.1 X"), ("heading", "1.2 Y"), ("heading", "1.3 Z")],
                                  [section("1.1 X", pua_heavy, 0)], [pua_heavy])
    check("private-use-area heavy text is flagged as garbled", any("garbled" in f and "private-use" in f for f in flags), flags)

    non_english_tokens = "xqz vwk zzt plq mnb rst fgh jkl " * 20
    flags = ing.validate_chapter("1", "Title", [("heading", "1.1 X"), ("heading", "1.2 Y"), ("heading", "1.3 Z")],
                                  [section("1.1 X", non_english_tokens, 0)], [non_english_tokens])
    check("text with almost no common English words is flagged as garbled",
          any("garbled" in f and "common English words" in f for f in flags), flags)


def test_validate_chapter_gates():
    pages = [CLEAN_PARA]

    flags = ing.validate_chapter(None, None, [("heading", "1.1 X")], [section("1.1 X", CLEAN_PARA, 0)], pages)
    check("missing chapter title is flagged", any("chapter title not found" in f for f in flags), flags)

    flags = ing.validate_chapter("1", "Title", [("heading", "1.1 X")], [section("1.1 X", CLEAN_PARA, 0)], pages)
    check("fewer than 3 headings is flagged", any("heading(s) found" in f for f in flags), flags)

    blocks3 = [("heading", "1.1 X"), ("heading", "1.2 Y"), ("heading", "1.3 Z")]
    flags = ing.validate_chapter("1", "Title", blocks3,
                                  [section("1.1 X", CLEAN_PARA, 0), section("1.2 Y", "", 1)], pages)
    check("an empty section is flagged", any("empty section" in f for f in flags), flags)

    out_of_order = [("heading", "1.2 Y"), ("heading", "1.1 X"), ("heading", "1.3 Z")]
    flags = ing.validate_chapter("1", "Title", out_of_order,
                                  [section("1.2 Y", CLEAN_PARA, 0), section("1.1 X", CLEAN_PARA, 1)], pages)
    check("out-of-order numbered headings are flagged", any("section order" in f for f in flags), flags)

    flags = ing.validate_chapter("1", "Title", blocks3,
                                  [section("1.1 X", CLEAN_PARA, 0), section("1.2 Y", CLEAN_PARA, 1)], pages)
    check("a clean chapter has no flags", flags == [], flags)

    sparse_page = ["too short"]
    flags = ing.validate_chapter("1", "Title", blocks3,
                                  [section("1.1 X", CLEAN_PARA, 0), section("1.2 Y", CLEAN_PARA, 1)], sparse_page)
    check("a near-blank page is flagged", any("possibly blank/scanned-image page" in f for f in flags), flags)


def test_skip_logic():
    key = ("11", "Biology", "The Living World")
    check("not skipped when nothing exists and no checkpoint", not ing.should_skip(key, set(), {}, force=False))
    check("skipped when already in ncert_sections", ing.should_skip(key, {key}, {}, force=False))
    check("--force overrides an existing-in-DB skip", not ing.should_skip(key, {key}, {}, force=True))

    checkpoint = {"11|Biology|The Living World": {"status": "loaded"}}
    check("skipped when the checkpoint says loaded", ing.should_skip(key, set(), checkpoint, force=False))
    check("--force overrides a checkpoint skip", not ing.should_skip(key, set(), checkpoint, force=True))

    other_key = ("12", "Chemistry", "Some Other Chapter")
    check("a different chapter is not skipped", not ing.should_skip(other_key, {key}, checkpoint, force=False))


def test_merge_wrapped_headings():
    lines = [
        "The previous section ended here.",
        "1.2.2",
        "Genus",
        "Genus comprises a group of related species.",
    ]
    merged = ing.merge_wrapped_headings(lines)
    check("a bare heading number is merged with its title on the next line",
          merged == [
              "The previous section ended here.",
              "1.2.2 Genus",
              "Genus comprises a group of related species.",
          ], merged)

    sentence_after_number = [
        "See note 1.2.2",
        "1.2.2",
        "this sentence happens to start with a lowercase word and keeps going on and on.",
    ]
    merged = ing.merge_wrapped_headings(sentence_after_number)
    check("a long lowercase-starting continuation line is not merged as a heading title",
          merged[1] == "1.2.2", merged)

    no_bare_numbers = ["Just a normal paragraph.", "With two lines."]
    check("text with no bare heading numbers is unchanged",
          ing.merge_wrapped_headings(no_bare_numbers) == no_bare_numbers)


def test_recover_chapter_title():
    lines = [
        "...range and",
        "THE LIVING WORLD",
        "CHAPTER  1",
        "1.1 Diversity in the Living World",
    ]
    check("an all-caps title directly above 'CHAPTER n' is recovered",
          ing.recover_chapter_title(lines, "1") == "The Living World")

    check("no recovery when the chapter number isn't found", ing.recover_chapter_title(lines, "9") is None)

    lines_no_caps_above = [
        "some ordinary paragraph line.",
        "CHAPTER  1",
        "1.1 Diversity in the Living World",
    ]
    check("no recovery when the line above isn't a standalone caps phrase",
          ing.recover_chapter_title(lines_no_caps_above, "1") is None)


def test_write_chapter_log():
    """write_chapter_log posts one row to ncert_chapter_log with the service key headers and the
    fields rounded/passed through as server.py's own _log_ncert_chapter_event does. No network --
    requests.post is monkeypatched for the duration of this test only."""
    calls = []

    class FakeResp:
        status_code = 200

    def fake_post(url, headers=None, json=None, **kw):
        calls.append((url, headers, json))
        return FakeResp()

    orig_post = ing.requests.post
    ing.requests.post = fake_post
    try:
        ing.write_chapter_log(
            "https://example.supabase.co", "service-key", "11", "Biology", "The Living World",
            source="pdf", cost=0.0123456, model_calls=3, model="deepseek-flash",
            pages=5, extract_seconds=1.234, sections=3, words=500,
        )
    finally:
        ing.requests.post = orig_post

    check("exactly one POST made", len(calls) == 1, calls)
    url, headers, body = calls[0]
    check("posted to ncert_chapter_log", url.endswith("/rest/v1/ncert_chapter_log"), url)
    check("service key used for auth", headers.get("apikey") == "service-key" and headers.get("Authorization") == "Bearer service-key", headers)
    check("cost rounded to 6 decimals", body["keywords_cost_usd"] == round(0.0123456, 6), body)
    check("other fields passed through", (
        body["class"] == "11" and body["subject"] == "Biology" and body["chapter"] == "The Living World"
        and body["source"] == "pdf" and body["model_calls"] == 3 and body["model"] == "deepseek-flash"
        and body["pages"] == 5 and body["extract_seconds"] == 1.234 and body["sections"] == 3 and body["words"] == 500
    ), body)


def test_resolve_class_subject():
    from pathlib import Path
    root = Path("ncert_pdfs")
    pdf = root / "Class11_Biology" / "01-The-Living-World.pdf"
    check("class/subject resolved from the folder name",
          ing.resolve_class_subject(pdf, root, None, None) == ("11", "Biology"))
    check("explicit overrides win over the folder name",
          ing.resolve_class_subject(pdf, root, "12", "Chemistry") == ("12", "Chemistry"))

    flat_pdf = root / "some_chapter.pdf"
    check("no folder match and no override leaves both unresolved",
          ing.resolve_class_subject(flat_pdf, root, None, None) == (None, None))
    check("a single override combines with the folder name for the other field",
          ing.resolve_class_subject(pdf, root, "12", None) == ("12", "Biology"))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_garbled_font_check()
    test_validate_chapter_gates()
    test_skip_logic()
    test_merge_wrapped_headings()
    test_recover_chapter_title()
    test_write_chapter_log()
    test_resolve_class_subject()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
