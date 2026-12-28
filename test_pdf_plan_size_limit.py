"""Regression test for the Pro/Max PDF size and page limits (server.py's PDF_LIMITS /
validate_pdf_limits).

History: a 5MB PDF (labelled "NEET-AI-demo-5MB", 27 pages) was rejected with a 413 for a Pro
account. First fix (PDF_LIMITS["pro"/"max"]["max_mb"]: 10/20 -> 5, see git history) turned out
not to be the actual blocker for that file -- its real problem was the page-count cap, which was
left at pro=20/max=25 in that fix and is raised here:

1. PDF_LIMITS["pro"/"max"]["max_pages"]: 20/25 -> 30/30 -- this task's own requirement. free's
   page cap (5) and every size limit (free=3MB, pro/max=5MB with the existing 0.25MB tolerance,
   see PDF_SIZE_TOLERANCE_MB) are unchanged.
2. The 413 message now names only the limit(s) that actually failed (exceeds_size and/or
   exceeds_pages, both returned in detail), in this plan's own real numbers -- previously it
   always quoted both the size and page cap regardless of which one actually failed, reading as
   if a PDF fine on size but over on pages (or vice versa) had both problems.
3. chat.html never hardcodes a plan's MB/page numbers -- pdfLimits/the 413 detail always come
   from this same PDF_LIMITS dict, so there is nothing to keep in sync on the client side; its
   message-rendering branches are covered by test_chat_413_error_handling.py instead.

The bug report's own 27-page/5MB demo file now passes on both pro and max (previously still
blocked on pages even after the size fix) -- see test_demo_repro_file_now_passes.

Needs a real server.py import but no network: get_user_plan is monkeypatched per-test (and
restored in a try/finally in every test that touches it -- under pytest, a module's own
`if __name__ == "__main__"` block never runs, so restoring only there would leak the patch into
every later test file in the same pytest session).

Run with: .venv/Scripts/python.exe test_pdf_plan_size_limit.py
"""
import asyncio
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server
import fitz
from fastapi import HTTPException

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


def _build_pdf_b64(target_bytes, pages=1):
    """A real, readable PDF of exactly `pages` pages, padded to within a couple bytes of
    target_bytes via a harmless %-comment line right after the header (fitz/poppler tolerate
    this), then base64-encoded the same way the client sends it."""
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), "NEET-AI-demo-5MB test content")
    base = doc.tobytes()
    doc.close()
    header_end = base.index(b"\n") + 1
    pad_len = max(0, target_bytes - len(base) - 2)
    padding = b"%" + (b"A" * pad_len) + b"\n"
    padded = base[:header_end] + padding + base[header_end:]
    return base64.b64encode(padded).decode("ascii")


def _patch_plan(plan):
    async def fake_get_user_plan(user_id):
        return plan
    server.get_user_plan = fake_get_user_plan


_orig_get_user_plan = server.get_user_plan
MB = 1024 * 1024


def test_server_side_numbers_match_task():
    print("\n# PDF_LIMITS: pro/max page cap is 30, size caps and free are untouched")
    check("free unchanged: 3MB / 5 pages", server.PDF_LIMITS["free"] == {"max_mb": 3, "max_pages": 5}, server.PDF_LIMITS["free"])
    check("pro: 5MB (unchanged) / 30 pages (was 20)", server.PDF_LIMITS["pro"] == {"max_mb": 5, "max_pages": 30}, server.PDF_LIMITS["pro"])
    check("max: 5MB (unchanged) / 30 pages (was 25)", server.PDF_LIMITS["max"] == {"max_mb": 5, "max_pages": 30}, server.PDF_LIMITS["max"])
    check("pro/max size tolerance is still 0.25MB (unchanged)", server.PDF_SIZE_TOLERANCE_MB == {"pro": 0.25, "max": 0.25})


def test_demo_repro_file_now_passes():
    print("\n# The bug report's own 27-page/5MB demo file now passes on both pro and max (previously still blocked on pages after the size-only fix)")
    try:
        for plan in ("pro", "max"):
            _patch_plan(plan)
            pdf_b64 = _build_pdf_b64(int(5 * MB) - (10 * 1024), pages=27)
            try:
                asyncio.run(server.validate_pdf_limits(pdf_b64, "some-user-id"))
                check(f"{plan}: 27-page/~5MB demo file accepted", True)
            except HTTPException as e:
                check(f"{plan}: 27-page/~5MB demo file accepted", False, e.detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


def test_31_page_pdf_rejected_naming_only_the_page_limit():
    print("\n# A 31-page PDF (under 5MB) is rejected, and the message names only the page limit, not the size")
    try:
        for plan in ("pro", "max"):
            _patch_plan(plan)
            pdf_b64 = _build_pdf_b64(int(4 * MB), pages=31)
            try:
                asyncio.run(server.validate_pdf_limits(pdf_b64, "some-user-id"))
                check(f"{plan}: 31-page PDF rejected", False)
            except HTTPException as e:
                detail = e.detail
                check(f"{plan}: 31-page PDF rejected with 413", e.status_code == 413, e.status_code)
                check(f"{plan}: exceeds_pages is True, exceeds_size is False", detail.get("exceeds_pages") is True and detail.get("exceeds_size") is False, detail)
                check(f"{plan}: detail.max_pages is this plan's real cap (30)", detail.get("max_pages") == 30, detail)
                check(f"{plan}: message names the 30-page limit", "30" in detail.get("message", ""), detail)
                check(f"{plan}: message does not name the size limit (it wasn't the problem)", "MB" not in detail.get("message", "").split("Upgrade")[0], detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


def test_oversize_mb_pdf_rejected_naming_only_the_size_limit():
    print("\n# A 6MB PDF (under the page cap) is rejected, and the message names only the size limit, not the pages")
    try:
        for plan in ("pro", "max"):
            _patch_plan(plan)
            pdf_b64 = _build_pdf_b64(6 * MB, pages=2)
            try:
                asyncio.run(server.validate_pdf_limits(pdf_b64, "some-user-id"))
                check(f"{plan}: 6MB PDF rejected", False)
            except HTTPException as e:
                detail = e.detail
                check(f"{plan}: 6MB PDF rejected with 413", e.status_code == 413, e.status_code)
                check(f"{plan}: exceeds_size is True, exceeds_pages is False", detail.get("exceeds_size") is True and detail.get("exceeds_pages") is False, detail)
                check(f"{plan}: detail.max_mb is this plan's real cap (5)", detail.get("max_mb") == 5, detail)
                check(f"{plan}: detail.size_mb reflects the actual ~6MB file, not the cap", detail.get("size_mb", 0) > 5.5, detail)
                check(f"{plan}: message names the 5MB limit", "5MB" in detail.get("message", ""), detail)
                check(f"{plan}: message does not name the page limit (it wasn't the problem)", "page" not in detail.get("message", "").split("Upgrade")[0], detail)
                check(f"{plan}: next_tier points past max only for pro", (detail.get("next_tier") == "Max") == (plan == "pro"), detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


def test_pro_and_max_accept_os_rounded_5mb_file():
    print("\n# A file that Windows/macOS would still display as \"5 MB\" (up to ~5.25 MiB) is still accepted, not rejected on rounding")
    try:
        for plan in ("pro", "max"):
            _patch_plan(plan)
            pdf_b64 = _build_pdf_b64(int(5.2 * MB), pages=2)  # over 5MB, under the 5.25MB tolerance
            try:
                asyncio.run(server.validate_pdf_limits(pdf_b64, "some-user-id"))
                check(f"{plan}: 5.2MB PDF (OS-rounds to \"5 MB\") accepted", True)
            except HTTPException as e:
                check(f"{plan}: 5.2MB PDF (OS-rounds to \"5 MB\") accepted", False, e.detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


def test_free_plan_unchanged():
    print("\n# free plan: 3MB / 5-page caps are untouched by this task")
    try:
        _patch_plan("free")
        over_size_pdf = _build_pdf_b64(3 * MB + (100 * 1024), pages=1)  # ~3.1MB, over the 3MB cap, within the 5-page cap
        try:
            asyncio.run(server.validate_pdf_limits(over_size_pdf, "some-user-id"))
            check("free: 3.1MB PDF rejected", False)
        except HTTPException as e:
            check("free: 3.1MB PDF rejected with 413", e.status_code == 413, e.status_code)
            check("free: detail.max_mb is still 3", e.detail.get("max_mb") == 3, e.detail)
            check("free: rejection is for size only", e.detail.get("exceeds_size") is True and e.detail.get("exceeds_pages") is False, e.detail)

        over_pages_pdf = _build_pdf_b64(int(1 * MB), pages=6)  # under 3MB, over the unchanged 5-page cap
        try:
            asyncio.run(server.validate_pdf_limits(over_pages_pdf, "some-user-id"))
            check("free: 6-page PDF rejected", False)
        except HTTPException as e:
            check("free: 6-page PDF rejected with 413", e.status_code == 413, e.status_code)
            check("free: detail.max_pages is still 5", e.detail.get("max_pages") == 5, e.detail)
            check("free: rejection is for pages only", e.detail.get("exceeds_pages") is True and e.detail.get("exceeds_size") is False, e.detail)

        just_under_pdf = _build_pdf_b64(int(2.9 * MB), pages=4)
        try:
            asyncio.run(server.validate_pdf_limits(just_under_pdf, "some-user-id"))
            check("free: 2.9MB/4-page PDF (under its unchanged caps) still accepted", True)
        except HTTPException as e:
            check("free: 2.9MB/4-page PDF (under its unchanged caps) still accepted", False, e.detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_server_side_numbers_match_task()
    test_demo_repro_file_now_passes()
    test_31_page_pdf_rejected_naming_only_the_page_limit()
    test_oversize_mb_pdf_rejected_naming_only_the_size_limit()
    test_pro_and_max_accept_os_rounded_5mb_file()
    test_free_plan_unchanged()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)
