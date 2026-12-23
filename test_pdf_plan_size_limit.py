"""Regression test for the Pro/Max PDF size limit fix: a 5MB PDF (labelled "NEET-AI-demo-5MB",
27 pages) was rejected with a 413 for a Pro account.

The 10MB/20MB size caps for pro/max were already well above 5MB, so a true 5MB file never
tripped PDF_LIMITS' size check (validate_pdf_limits in server.py) on its own. What this fix
actually changes:

1. PDF_LIMITS["pro"]/["max"]["max_mb"] are now 5 (was 10/20) -- the task's own requirement,
   independent of the bug report's specific repro file.
2. PDF_SIZE_TOLERANCE_MB adds 0.25 MB of slack to pro/max's size comparison only, so a file an OS
   file manager displays as "5 MB" (which can really be a little over 5 * 1024 * 1024 bytes --
   Windows/macOS round the figure they show) is accepted instead of rejected on that display
   rounding. free's 3MB cap is untouched -- same byte-exact comparison as before.
3. chat.html never hardcodes a plan's MB/page numbers -- pdfLimits is always populated from this
   same PDF_LIMITS dict (via /guest-usage-status, the usage-banner refresh, and the 413 response
   itself), so there is nothing to keep in sync there.

Note: the specific demo file in the bug report is also 27 pages, over pro's 20-page and max's
25-page caps (both unchanged by this task) -- see test_demo_repro_file_still_blocked_on_pages.
A 5MB file within the page cap now passes for every paid tier (test_pro_and_max_accept_5mb_file).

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

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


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
    print("\n# PDF_LIMITS: pro/max size cap is 5MB, page caps and free are untouched")
    check("free unchanged: 3MB / 5 pages", server.PDF_LIMITS["free"] == {"max_mb": 3, "max_pages": 5}, server.PDF_LIMITS["free"])
    check("pro: 5MB / 20 pages (was 10MB)", server.PDF_LIMITS["pro"] == {"max_mb": 5, "max_pages": 20}, server.PDF_LIMITS["pro"])
    check("max: 5MB / 25 pages (was 20MB)", server.PDF_LIMITS["max"] == {"max_mb": 5, "max_pages": 25}, server.PDF_LIMITS["max"])
    check("free gets no size tolerance (byte-exact, unchanged)", server.PDF_SIZE_TOLERANCE_MB.get("free", 0) == 0)
    check("pro/max tolerance puts the effective cap at ~5.25MB", server.PDF_LIMITS["pro"]["max_mb"] + server.PDF_SIZE_TOLERANCE_MB["pro"] == 5.25)


def test_pro_and_max_accept_5mb_file():
    print("\n# A PDF just under 5MB, well within the page cap, passes for pro and max")
    try:
        for plan in ("pro", "max"):
            _patch_plan(plan)
            pdf_b64 = _build_pdf_b64(int(5 * MB) - (10 * 1024), pages=3)
            try:
                asyncio.run(server.validate_pdf_limits(pdf_b64, "some-user-id"))
                check(f"{plan}: ~5MB/3-page PDF accepted", True)
            except HTTPException as e:
                check(f"{plan}: ~5MB/3-page PDF accepted", False, e.detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


def test_pro_and_max_accept_os_rounded_5mb_file():
    print("\n# A file that Windows/macOS would still display as \"5 MB\" (up to ~5.25 MiB) is accepted, not rejected on rounding")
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


def test_clearly_over_is_rejected_with_correct_per_plan_message():
    print("\n# A clearly-over-limit PDF (6MB) is rejected, and the message/detail shows this plan's real 5MB cap")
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
                check(f"{plan}: detail.max_mb is this plan's real cap (5)", detail.get("max_mb") == 5, detail)
                check(f"{plan}: detail.size_mb reflects the actual ~6MB file, not the cap", detail.get("size_mb", 0) > 5.5, detail)
                check(f"{plan}: message states the 5MB cap", "5MB" in detail.get("message", ""), detail)
                check(f"{plan}: next_tier points past max only for pro", (detail.get("next_tier") == "Max") == (plan == "pro"), detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


def test_free_plan_behavior_unchanged():
    print("\n# free plan: 3MB cap is untouched (no new tolerance), still rejects just over 3MB")
    try:
        _patch_plan("free")
        just_over_pdf = _build_pdf_b64(3 * MB + (100 * 1024), pages=1)  # ~3.1MB, clearly over 3MB, no tolerance applies
        try:
            asyncio.run(server.validate_pdf_limits(just_over_pdf, "some-user-id"))
            check("free: 3.1MB PDF rejected", False)
        except HTTPException as e:
            check("free: 3.1MB PDF rejected with 413", e.status_code == 413, e.status_code)
            check("free: detail.max_mb is still 3", e.detail.get("max_mb") == 3, e.detail)

        just_under_pdf = _build_pdf_b64(int(2.9 * MB), pages=1)
        try:
            asyncio.run(server.validate_pdf_limits(just_under_pdf, "some-user-id"))
            check("free: 2.9MB PDF (under its unchanged 3MB cap) still accepted", True)
        except HTTPException as e:
            check("free: 2.9MB PDF (under its unchanged 3MB cap) still accepted", False, e.detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


def test_demo_repro_file_still_blocked_on_pages():
    print("\n# The bug report's own 27-page/5MB demo file: size now passes, but 27 pages is still over pro's 20 and max's 25 -- unaffected by this task (page caps are explicitly left unchanged)")
    try:
        for plan, max_pages in (("pro", 20), ("max", 25)):
            _patch_plan(plan)
            pdf_b64 = _build_pdf_b64(int(4.9 * MB), pages=27)
            try:
                asyncio.run(server.validate_pdf_limits(pdf_b64, "some-user-id"))
                check(f"{plan}: 27-page demo file rejected (still over its {max_pages}-page cap)", False)
            except HTTPException as e:
                detail = e.detail
                check(f"{plan}: 27-page demo file rejected with 413", e.status_code == 413, e.status_code)
                check(f"{plan}: rejection is for pages (27), not size (file is under 5MB)", detail.get("pages") == 27 and detail.get("size_mb", 99) < 5, detail)
    finally:
        server.get_user_plan = _orig_get_user_plan


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_server_side_numbers_match_task()
    test_pro_and_max_accept_5mb_file()
    test_pro_and_max_accept_os_rounded_5mb_file()
    test_clearly_over_is_rejected_with_correct_per_plan_message()
    test_free_plan_behavior_unchanged()
    test_demo_repro_file_still_blocked_on_pages()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)
