"""Regression test for tools/go_public.py, the one-switch hidden->public SEO toggle.

Covers the two things that matter most: (1) this repo is actually in HIDDEN mode right now (the
safe default for a site not yet launch-ready -- if this ever fails, the site is leaking into
search results when it shouldn't be), and (2) --apply on a fresh copy produces a fully consistent
PUBLIC mode, with admin/contractor pages still noindex throughout.

Run with: python test_go_public.py
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import conftest  # noqa: F401  -- harmless here (no server.py import), kept for suite consistency
import go_public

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
        print(f"  FAIL: {label}  {detail}")


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


REAL_ROOT = go_public.repo_root()


def test_repo_is_in_hidden_mode():
    print("\n# This repo's real checkout is in HIDDEN mode")
    report = go_public.inspect(REAL_ROOT)
    mode, problems = go_public.classify_mode(report)
    check("mode is 'hidden'", mode == "hidden", f"mode={mode} problems={problems}")
    check("no problems reported", not problems, str(problems))
    check("found at least one public page (sanity check)", len(report["public_files"]) > 0, "")
    check("found at least one admin/contractor page (sanity check)", len(report["admin_files"]) > 0, "")


def _make_temp_copy():
    tmp = tempfile.mkdtemp(prefix="go_public_test_")
    shutil.copy(os.path.join(REAL_ROOT, "robots.txt"), tmp)
    shutil.copy(os.path.join(REAL_ROOT, "vercel.json"), tmp)
    for fname in go_public.list_html_files(REAL_ROOT):
        shutil.copy(os.path.join(REAL_ROOT, fname), tmp)
    return tmp


def test_apply_produces_consistent_public_mode():
    print("\n# --apply on a temp copy produces a fully consistent PUBLIC mode")
    tmp = _make_temp_copy()
    try:
        rc = go_public.cmd_apply(tmp)
        check("cmd_apply returned 0", rc == 0, str(rc))

        report = go_public.inspect(tmp)
        mode, problems = go_public.classify_mode(report)
        check("mode is 'public' after --apply", mode == "public", f"mode={mode} problems={problems}")
        check("no problems reported after --apply", not problems, str(problems))

        check(
            "every admin/contractor page still has noindex",
            all(report["admin_noindex"].values()),
            str(report["admin_noindex"]),
        )
        check(
            "every public page had noindex removed",
            not any(report["public_noindex"].values()),
            str(report["public_noindex"]),
        )
        check(
            "vercel.json's admin/contractor block still has X-Robots-Tag",
            report["vercel_admin_block_robots_tag"],
            "",
        )
        check(
            "vercel.json's toggle-able blocks have no X-Robots-Tag left",
            not report["vercel_any_toggle_robots_tag"],
            "",
        )
        check("robots.txt matches the public template", report["robots_text"] == go_public.ROBOTS_PUBLIC, report["robots_text"])
        check("robots.txt disallows /admin- forever", "Disallow: /admin-" in report["robots_text"], report["robots_text"])
        check("robots.txt disallows /contractor- forever", "Disallow: /contractor-" in report["robots_text"], report["robots_text"])
        check("robots.txt lists the sitemap", "Sitemap:" in report["robots_text"], report["robots_text"])

        # A re-run of --check against the now-public temp copy must itself report success.
        check("--check on the now-public copy exits 0", go_public.cmd_check(tmp) == 0, "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_refuses_on_staging_branch():
    """--apply must never run against a staging checkout -- see go_public.py's own module
    docstring for why vercel.json can't enforce the staging noindex guarantee by host alone."""
    print("\n# --apply refuses when the current branch is 'staging'")
    # A temp copy, not REAL_ROOT -- cmd_apply writes files once past this check, and the check
    # itself is exactly what's under test here, so a latent bug in it must never risk mutating
    # this repo's own real files.
    tmp = _make_temp_copy()
    orig = go_public.current_branch
    go_public.current_branch = lambda root: "staging"
    try:
        rc = go_public.cmd_apply(tmp)
        check("cmd_apply returns non-zero on the staging branch", rc != 0, str(rc))
        robots_text = go_public.read_raw(os.path.join(tmp, "robots.txt")).replace("\r\n", "\n")
        check("robots.txt untouched", robots_text == go_public.ROBOTS_HIDDEN, robots_text)
    finally:
        go_public.current_branch = orig
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_repo_is_in_hidden_mode()
    test_apply_produces_consistent_public_mode()
    test_apply_refuses_on_staging_branch()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
