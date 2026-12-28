"""Tests for the "New chapter (manual)" editor's backend: POST /admin/ncert-content/chapter/create
in server.py. Builds a chapter entirely from hand-typed sections -- no PDF, no extraction, no
model calls (keyword generation is a separate, later, on-request step).

Fully offline, same style as test_admin_ncert_content.py / test_ncert_save_all.py: Supabase is an
in-memory fake table, no real network/model calls.

Run with: python test_ncert_manual_chapter.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import server
import test_admin_ncert_content as base  # reuses FakeAsyncClient/setup/CLEAN_PARA

ADMIN_KEY = base.ADMIN_KEY
CONTRACTOR_KEY = base.CONTRACTOR_KEY
setup = base.setup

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


def three_good_sections():
    return [
        {"heading": "9.1 One", "text": base.CLEAN_PARA},
        {"heading": "9.2 Two", "text": base.CLEAN_PARA},
        {"heading": "9.3 Three", "text": base.CLEAN_PARA},
    ]


def create_chapter(tc, sections, chapter="Manual Test Chapter", cls="11", subject="Biology", overwrite=False, key=ADMIN_KEY):
    headers = {"X-Admin-Key": key} if key else None
    return tc.post(
        "/admin/ncert-content/chapter/create",
        json={"class": cls, "subject": subject, "chapter_title": chapter, "sections": sections, "overwrite": overwrite},
        headers=headers,
    )


def test_creates_a_brand_new_chapter_in_one_write():
    print("\n# A brand new chapter (no existing rows) is written in one safe-replace cycle")
    tc, fake = setup()
    res = create_chapter(tc, three_good_sections())
    data = res.json()
    check("no error", not data.get("error"), data)
    check("3 sections written", data.get("section_count") == 3, data)
    check("chapter name echoed back", data.get("chapter") == "Manual Test Chapter", data)

    rows = fake.table.get({"class": "eq.11", "subject": "eq.Biology", "chapter": "eq.Manual Test Chapter", "order": "ordinal"})
    check("3 rows actually landed", len(rows) == 3, rows)
    check("headings/ordinals correct", [r["heading"] for r in rows] == ["9.1 One", "9.2 Two", "9.3 Three"], rows)
    check("ordinals are 0,1,2 regardless of client input", [r["ordinal"] for r in rows] == [0, 1, 2], rows)

    sections_posts = [c for c in fake.calls if c[0] == "POST" and "ncert_sections" in c[1]]
    sections_deletes = [c for c in fake.calls if c[0] == "DELETE" and "ncert_sections" in c[1]]
    sections_patches = [c for c in fake.calls if c[0] == "PATCH" and "ncert_sections" in c[1]]
    check("exactly one insert call", len(sections_posts) == 1, sections_posts)
    check("exactly one (no-op) delete call", len(sections_deletes) == 1, sections_deletes)
    check("exactly one rename-back call", len(sections_patches) == 1, sections_patches)

    check("one ncert_chapter_log row, source manual", len(fake.chapter_log.rows) == 1 and fake.chapter_log.rows[0].get("source") == "manual", fake.chapter_log.rows)

    deepseek_calls = fake.calls  # DeepSeek keyword generation would show up as provider_usage_log POSTs
    kw_posts = [c for c in deepseek_calls if c[0] == "POST" and "provider_usage_log" in c[1]]
    check("no keyword-generation cost logged (manual create does not call the model)", kw_posts == [], kw_posts)
    check("no section carries keywords yet", all(r.get("keywords") is None for r in rows), rows)


FIGURE_LINE_TEXT = (
    "This section has a hand-added figure line for a reaction the ingest strips from the PDF. "
    "(A) X⁰⁺–Y(R) ⇌ (B) X⁰⁻–Z(R) – Fig. 9.1 zwitterion equilibrium, where δ and σ label the bonds."
)


def test_figure_line_symbols_survive_manual_create_byte_identical():
    print("\n# A hand-typed section with figure-line symbols (arrows, en dash, charges, Greek) saves unchanged")
    tc, fake = setup()
    sections = [
        {"heading": "9.1 One", "text": FIGURE_LINE_TEXT},
        {"heading": "9.2 Two", "text": base.CLEAN_PARA},
        {"heading": "9.3 Three", "text": base.CLEAN_PARA},
    ]
    data = create_chapter(tc, sections).json()
    check("no error", not data.get("error"), data)

    rows = fake.table.get({"class": "eq.11", "subject": "eq.Biology", "chapter": "eq.Manual Test Chapter", "order": "ordinal"})
    check("3 rows written", len(rows) == 3, rows)
    check("figure-line text is byte-identical to what was submitted, every symbol intact",
          rows[0]["text"] == FIGURE_LINE_TEXT, detail=repr(rows[0]["text"]))


def test_existing_chapter_blocked_without_overwrite():
    print("\n# Saving into an existing chapter name is blocked unless overwrite is set")
    tc, fake = setup()
    create_chapter(tc, three_good_sections())
    res = create_chapter(tc, three_good_sections())
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions overwrite", "overwrite" in data["error"].lower() or "already exists" in data["error"].lower(), data)

    rows = fake.table.get({"class": "eq.11", "subject": "eq.Biology", "chapter": "eq.Manual Test Chapter"})
    check("still exactly 3 rows (second attempt did not duplicate)", len(rows) == 3, rows)


def test_overwrite_replaces_safely():
    print("\n# Overwrite replaces the existing chapter's sections in one safe-replace cycle")
    tc, fake = setup()
    create_chapter(tc, three_good_sections())
    new_sections = [
        {"heading": "9.1 One (rewritten)", "text": base.CLEAN_PARA},
        {"heading": "9.2 Two (rewritten)", "text": base.CLEAN_PARA},
        {"heading": "9.3 Three (rewritten)", "text": base.CLEAN_PARA},
    ]
    res = create_chapter(tc, new_sections, overwrite=True)
    data = res.json()
    check("no error", not data.get("error"), data)
    rows = fake.table.get({"class": "eq.11", "subject": "eq.Biology", "chapter": "eq.Manual Test Chapter", "order": "ordinal"})
    check("exactly 3 rows (old ones replaced, not appended)", len(rows) == 3, rows)
    check("headings are the rewritten ones", [r["heading"] for r in rows] == [s["heading"] for s in new_sections], rows)


def test_empty_heading_blocked():
    print("\n# A blank heading is rejected before anything is written")
    tc, fake = setup()
    sections = three_good_sections()
    sections[1]["heading"] = "   "
    res = create_chapter(tc, sections, chapter="Blank Heading Chapter")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions heading", "heading" in data["error"].lower(), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_duplicate_ordinals_blocked():
    print("\n# Explicit duplicate ordinals in the submitted sections are rejected")
    tc, fake = setup()
    sections = [
        {"heading": "9.1 One", "text": base.CLEAN_PARA, "ordinal": 0},
        {"heading": "9.2 Two", "text": base.CLEAN_PARA, "ordinal": 0},
    ]
    res = create_chapter(tc, sections, chapter="Dup Ordinal Chapter")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions duplicate ordinal", "duplicate" in data["error"].lower() and "ordinal" in data["error"].lower(), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_too_few_sections_blocked_by_structural_validation():
    print("\n# A single section fails the minimum-headings structural check (validate_sections)")
    tc, fake = setup()
    res = create_chapter(tc, [{"heading": "9.1 Only One", "text": base.CLEAN_PARA}], chapter="Too Short Chapter")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions validation failure", "validation" in data["error"].lower(), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_short_section_warns_but_still_saves():
    print("\n# A 1-word section is a warning now, not a block -- the chapter still saves")
    tc, fake = setup()
    sections = three_good_sections()
    sections[1]["text"] = "Word"
    res = create_chapter(tc, sections, chapter="Short Section Warn Chapter")
    data = res.json()
    check("no error", not data.get("error"), data)
    check("3 sections written", data.get("section_count") == 3, data)
    check("warning present", isinstance(data.get("warning"), str) and "under 3 words" in data["warning"], data)
    check("warning names the short section's heading", sections[1]["heading"] in data["warning"], data)

    rows = fake.table.get({"class": "eq.11", "subject": "eq.Biology", "chapter": "eq.Short Section Warn Chapter", "order": "ordinal"})
    check("3 rows actually written, including the short one", len(rows) == 3, rows)
    check("short section's text landed unchanged", rows[1]["text"] == "Word", rows)


def test_two_word_section_also_warns_not_blocks():
    print("\n# A 2-word section (still under MIN_SECTION_WORDS=3) also warns, never blocks")
    tc, fake = setup()
    sections = three_good_sections()
    sections[0]["text"] = "Two words"
    res = create_chapter(tc, sections, chapter="Two Word Warn Chapter")
    data = res.json()
    check("no error", not data.get("error"), data)
    check("warning present", "under 3 words" in (data.get("warning") or ""), data)


def test_zero_word_section_still_blocked():
    print("\n# A genuinely empty (zero-word) section still blocks -- never just a warning")
    tc, fake = setup()
    sections = three_good_sections()
    sections[2]["text"] = "   "
    res = create_chapter(tc, sections, chapter="Zero Word Still Blocked Chapter")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions validation failure", "validation" in data["error"].lower(), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_other_flags_still_block_even_with_a_short_section_present():
    print("\n# A duplicate heading still blocks even when a different section is merely short")
    tc, fake = setup()
    sections = three_good_sections()
    sections[1]["text"] = "Word"  # short on its own, would only warn
    sections[2]["heading"] = sections[0]["heading"]  # duplicate -- still blocks
    res = create_chapter(tc, sections, chapter="Short Plus Duplicate Chapter")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions duplicate", "duplicate" in data["error"].lower(), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_overwrite_still_works_with_a_short_section_warning():
    print("\n# Overwrite still replaces an existing chapter even with a short-section warning")
    tc, fake = setup()
    create_chapter(tc, three_good_sections(), chapter="Overwrite Warn Chapter")
    sections = three_good_sections()
    sections[0]["text"] = "Word"
    res = create_chapter(tc, sections, chapter="Overwrite Warn Chapter", overwrite=True)
    data = res.json()
    check("no error", not data.get("error"), data)
    check("warning present", "under 3 words" in (data.get("warning") or ""), data)
    rows = fake.table.get({"class": "eq.11", "subject": "eq.Biology", "chapter": "eq.Overwrite Warn Chapter", "order": "ordinal"})
    check("exactly 3 rows (replaced, not appended)", len(rows) == 3, rows)


def test_duplicate_headings_blocked():
    print("\n# Two sections sharing the same heading fail validate_sections")
    tc, fake = setup()
    sections = three_good_sections()
    sections[1]["heading"] = sections[0]["heading"]
    res = create_chapter(tc, sections, chapter="Dup Heading Chapter")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions duplicate", "duplicate" in data["error"].lower(), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_empty_text_blocked():
    print("\n# A section with a heading but no text fails validate_sections (empty section)")
    tc, fake = setup()
    sections = three_good_sections()
    sections[2]["text"] = "   "
    res = create_chapter(tc, sections, chapter="Empty Text Chapter")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions validation failure", "validation" in data["error"].lower(), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_chapter_name_required():
    print("\n# A blank chapter name is rejected with a plain string error, not [object Object]")
    tc, fake = setup()
    res = create_chapter(tc, three_good_sections(), chapter="")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_chapter_name_cannot_collide_with_temp_label_marker():
    print("\n# A chapter name containing the internal temp-label marker is rejected")
    tc, fake = setup()
    res = create_chapter(tc, three_good_sections(), chapter="Weird__ncert_content_tmp__chapter")
    data = res.json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("nothing was written", fake.table.rows == [], fake.table.rows)


def test_contractor_and_no_key_rejected():
    print("\n# Contractor key and no key are both rejected on the manual-create endpoint")
    tc, fake = setup()
    server._admin_login_attempts.clear()
    res = create_chapter(tc, three_good_sections(), key=CONTRACTOR_KEY)
    check("contractor key refused (401)", res.status_code == 401, res.status_code)
    check("nothing was written", fake.table.rows == [], fake.table.rows)
    server._admin_login_attempts.clear()
    res2 = create_chapter(tc, three_good_sections(), key=None)
    check("no key refused (401)", res2.status_code == 401, res2.status_code)


def test_not_a_list_and_malformed_section_are_plain_string_errors():
    print("\n# Malformed bodies -- plain string errors, never [object Object]")
    tc, fake = setup()
    not_a_list = tc.post(
        "/admin/ncert-content/chapter/create",
        json={"class": "11", "subject": "Biology", "chapter_title": "X", "sections": "not a list"},
        headers={"X-Admin-Key": ADMIN_KEY},
    ).json()
    check("plain string error when sections is not a list", isinstance(not_a_list.get("error"), str), not_a_list)

    malformed = tc.post(
        "/admin/ncert-content/chapter/create",
        json={"class": "11", "subject": "Biology", "chapter_title": "X", "sections": ["not a dict"]},
        headers={"X-Admin-Key": ADMIN_KEY},
    ).json()
    check("plain string error for a malformed section entry", isinstance(malformed.get("error"), str), malformed)


def main():
    test_creates_a_brand_new_chapter_in_one_write()
    test_figure_line_symbols_survive_manual_create_byte_identical()
    test_existing_chapter_blocked_without_overwrite()
    test_overwrite_replaces_safely()
    test_empty_heading_blocked()
    test_duplicate_ordinals_blocked()
    test_too_few_sections_blocked_by_structural_validation()
    test_short_section_warns_but_still_saves()
    test_two_word_section_also_warns_not_blocks()
    test_zero_word_section_still_blocked()
    test_other_flags_still_block_even_with_a_short_section_present()
    test_overwrite_still_works_with_a_short_section_warning()
    test_duplicate_headings_blocked()
    test_empty_text_blocked()
    test_chapter_name_required()
    test_chapter_name_cannot_collide_with_temp_label_marker()
    test_contractor_and_no_key_rejected()
    test_not_a_list_and_malformed_section_are_plain_string_errors()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
