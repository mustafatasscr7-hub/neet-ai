"""Tests for POST /admin/ncert-content/keywords/all-pending in server.py -- the "Generate keywords
for all pending chapters" button above the chapters table on admin-ncert-content.html. Runs the
same per-chapter pending-only generation as POST /admin/ncert-content/keywords (see
test_ncert_keywords_generation.py), chapter by chapter, across every chapter with any pending
section, capped at NCERT_CONTENT_ALL_PENDING_COST_CAP/NCERT_CONTENT_ALL_PENDING_SECTION_CAP total
for the whole run.

Fully offline, same style/fakes as test_admin_ncert_content.py / test_ncert_keywords_generation.py:
Supabase is an in-memory fake table, DeepSeek is a fake client (no real network/model calls, no
real spend).

Run with: python test_ncert_all_pending_keywords.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import server
import test_admin_ncert_content as base  # reuses FakeAsyncClient/FakeDeepSeekClient/setup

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


def seed_chapter(fake, cls, subject, chapter, rows):
    """rows: [{"heading":, "text":, "keywords": None|str}, ...] in order -- ordinal is the index."""
    out = []
    for i, r in enumerate(rows):
        out.append(fake.table.insert({
            "class": cls, "subject": subject, "chapter": chapter,
            "heading": r["heading"], "ordinal": i, "text": r["text"],
            "word_count": len(r["text"].split()), "keywords": r.get("keywords"),
        })[0])
    return out


def call_all_pending(tc, key=ADMIN_KEY):
    headers = {"X-Admin-Key": key} if key else None
    return tc.post("/admin/ncert-content/keywords/all-pending", headers=headers)


def pending_rows(fake, cls, subject, chapter):
    return fake.table.get({"class": f"eq.{cls}", "subject": f"eq.{subject}", "chapter": f"eq.{chapter}", "order": "ordinal"})


def test_admin_only_contractor_rejected():
    print("\n# /admin/ncert-content/keywords/all-pending is admin-only, contractor key rejected")
    tc, fake = setup()
    seed_chapter(fake, "11", "Biology", "Animal Kingdom", [{"heading": "7.1 X", "text": base.CLEAN_PARA}])

    server._admin_login_attempts.clear()
    res = call_all_pending(tc, key=CONTRACTOR_KEY)
    check("contractor key refused (401)", res.status_code == 401, res.status_code)
    server._admin_login_attempts.clear()
    res2 = call_all_pending(tc, key=None)
    check("no key refused (401)", res2.status_code == 401, res2.status_code)
    server._admin_login_attempts.clear()
    res3 = call_all_pending(tc, key=ADMIN_KEY)
    check("admin key accepted", res3.status_code == 200 and not res3.json().get("error"), res3.json())


def test_no_pending_anywhere_is_a_noop():
    print("\n# No chapter has any pending section -- zero calls, zero chapters touched")
    tc, fake = setup()
    seed_chapter(fake, "11", "Biology", "Animal Kingdom", [{"heading": "7.1 X", "text": base.CLEAN_PARA, "keywords": "already, done"}])
    data = call_all_pending(tc).json()
    check("no error", not data.get("error"), data)
    check("zero chapters processed", data.get("chapters_processed") == 0, data)
    check("zero chapters skipped", data.get("chapters_skipped") == 0, data)
    check("zero sections", data.get("sections") == 0, data)
    check("empty results", data.get("results") == [], data)
    check("no DeepSeek calls made", server.deepseek_client.messages.calls == 0, server.deepseek_client.messages.calls)


def test_discovers_and_processes_multiple_pending_chapters():
    print("\n# Multiple pending chapters are each processed, done chapters are left alone")
    tc, fake = setup()
    seed_chapter(fake, "11", "Biology", "Animal Kingdom", [
        {"heading": "7.1 Pending", "text": base.CLEAN_PARA, "keywords": None},
    ])
    seed_chapter(fake, "12", "Chemistry", "Solutions", [
        {"heading": "2.1 Pending", "text": base.CLEAN_PARA, "keywords": None},
        {"heading": "2.2 Also Pending", "text": base.CLEAN_PARA, "keywords": None},
    ])
    seed_chapter(fake, "11", "Physics", "Units", [
        {"heading": "1.1 Already Done", "text": base.CLEAN_PARA, "keywords": "already, has, keywords"},
    ])

    data = call_all_pending(tc).json()
    check("no error", not data.get("error"), data)
    check("2 chapters processed (the untouched one is skipped entirely)", data.get("chapters_processed") == 2, data)
    check("0 chapters skipped (run never hit either cap)", data.get("chapters_skipped") == 0, data)
    check("3 sections attempted total (1 + 2)", data.get("sections") == 3, data)
    chapters_in_results = sorted(r["chapter"] for r in data.get("results", []))
    check("results cover exactly the two pending chapters", chapters_in_results == ["Animal Kingdom", "Solutions"], data.get("results"))

    rows_done = pending_rows(fake, "11", "Physics", "Units")
    check("the already-done chapter's keywords are untouched", rows_done[0]["keywords"] == "already, has, keywords", rows_done)
    rows_ak = pending_rows(fake, "11", "Biology", "Animal Kingdom")
    check("Animal Kingdom's section now has keywords", bool(rows_ak[0]["keywords"]), rows_ak)
    rows_sol = pending_rows(fake, "12", "Chemistry", "Solutions")
    check("both Solutions sections now have keywords", all(r["keywords"] for r in rows_sol), rows_sol)


def test_section_cap_stops_further_chapters():
    print("\n# A low NCERT_CONTENT_ALL_PENDING_SECTION_CAP stops later chapters, not just later sections")
    tc, fake = setup()
    seed_chapter(fake, "11", "Biology", "Chapter A", [
        {"heading": f"A.{i}", "text": base.CLEAN_PARA, "keywords": None} for i in range(5)
    ])
    seed_chapter(fake, "12", "Chemistry", "Chapter B", [
        {"heading": f"B.{i}", "text": base.CLEAN_PARA, "keywords": None} for i in range(5)
    ])

    orig_cap = server.NCERT_CONTENT_ALL_PENDING_SECTION_CAP
    server.NCERT_CONTENT_ALL_PENDING_SECTION_CAP = 3
    try:
        data = call_all_pending(tc).json()
    finally:
        server.NCERT_CONTENT_ALL_PENDING_SECTION_CAP = orig_cap

    check("no error", not data.get("error"), data)
    check("only the capped number of sections attempted total", data.get("sections") == 3, data)
    check("exactly 1 chapter actually processed (the cap fit inside chapter A alone)", data.get("chapters_processed") == 1, data)
    check("the second chapter was skipped, not even queried", data.get("chapters_skipped") == 1, data)
    skipped = [r for r in data["results"] if r.get("skipped")]
    check("skipped entry names chapter B", skipped and skipped[0]["chapter"] == "Chapter B", data["results"])

    rows_b = pending_rows(fake, "12", "Chemistry", "Chapter B")
    check("chapter B was never touched -- still all pending", all(not r["keywords"] for r in rows_b), rows_b)
    rows_a = pending_rows(fake, "11", "Biology", "Chapter A")
    check("chapter A has exactly 3 sections with keywords, 2 still pending", sum(1 for r in rows_a if r["keywords"]) == 3, rows_a)


def test_cost_cap_stops_further_chapters():
    print("\n# A low NCERT_CONTENT_ALL_PENDING_COST_CAP also stops later chapters")
    # Pin per-chapter concurrency to 1 so the cap is checked between chapters predictably (same
    # reasoning as test_dollar_cost_cap_enforced in test_ncert_keywords_generation.py).
    tc, fake = setup(deepseek_input_tokens=200_000)
    orig_concurrency = server.NCERT_CONTENT_KEYWORDS_CONCURRENCY
    orig_cap = server.NCERT_CONTENT_ALL_PENDING_COST_CAP
    server.NCERT_CONTENT_KEYWORDS_CONCURRENCY = 1
    server.NCERT_CONTENT_ALL_PENDING_COST_CAP = 0.05  # ~1 call's worth at the forced peak rate
    try:
        seed_chapter(fake, "11", "Biology", "Chapter A", [{"heading": "A.1", "text": base.CLEAN_PARA, "keywords": None}])
        seed_chapter(fake, "12", "Chemistry", "Chapter B", [{"heading": "B.1", "text": base.CLEAN_PARA, "keywords": None}])
        data = call_all_pending(tc).json()
    finally:
        server.NCERT_CONTENT_KEYWORDS_CONCURRENCY = orig_concurrency
        server.NCERT_CONTENT_ALL_PENDING_COST_CAP = orig_cap

    check("no error", not data.get("error"), data)
    check("exactly 1 chapter processed before the cost cap stopped the run", data.get("chapters_processed") == 1, data)
    check("1 chapter skipped", data.get("chapters_skipped") == 1, data)
    check("total cost stayed near the cap, not two chapters' worth", data.get("cost", 0) < 0.08, data.get("cost"))


def test_partial_failure_in_one_chapter_does_not_block_others():
    print("\n# A failing section in one chapter doesn't stop that chapter's rest or any other chapter")
    tc, fake = setup()
    seed_chapter(fake, "11", "Biology", "Chapter A", [
        {"heading": "A.1 Will Fail", "text": base.CLEAN_PARA, "keywords": None},
        {"heading": "A.2 Will Succeed", "text": base.CLEAN_PARA, "keywords": None},
    ])
    seed_chapter(fake, "12", "Chemistry", "Chapter B", [
        {"heading": "B.1 Fine", "text": base.CLEAN_PARA, "keywords": None},
    ])

    orig_gen = server.ncert_ingest_core_mod.generate_keywords_with_cost

    def flaky_gen(client, heading, text, is_peak):
        if "Will Fail" in heading:
            raise RuntimeError("simulated DeepSeek failure")
        return orig_gen(client, heading, text, is_peak)

    server.ncert_ingest_core_mod.generate_keywords_with_cost = flaky_gen
    try:
        data = call_all_pending(tc).json()
    finally:
        server.ncert_ingest_core_mod.generate_keywords_with_cost = orig_gen

    check("no top-level error", not data.get("error"), data)
    check("both chapters processed", data.get("chapters_processed") == 2, data)
    results_by_chapter = {r["chapter"]: r for r in data["results"]}
    check("chapter A reports 1 succeeded, 1 failed", results_by_chapter["Chapter A"]["succeeded"] == 1 and results_by_chapter["Chapter A"]["failed"] == 1, results_by_chapter)
    check("chapter B (unrelated) fully succeeded", results_by_chapter["Chapter B"]["succeeded"] == 1 and results_by_chapter["Chapter B"]["failed"] == 0, results_by_chapter)

    rows_a = pending_rows(fake, "11", "Biology", "Chapter A")
    check("the failed section in chapter A stayed pending", not rows_a[0]["keywords"], rows_a)
    check("the succeeded section in chapter A got its keywords", bool(rows_a[1]["keywords"]), rows_a)
    rows_b = pending_rows(fake, "12", "Chemistry", "Chapter B")
    check("chapter B's section got its keywords", bool(rows_b[0]["keywords"]), rows_b)


def main():
    test_admin_only_contractor_rejected()
    test_no_pending_anywhere_is_a_noop()
    test_discovers_and_processes_multiple_pending_chapters()
    test_section_cap_stops_further_chapters()
    test_cost_cap_stops_further_chapters()
    test_partial_failure_in_one_chapter_does_not_block_others()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
