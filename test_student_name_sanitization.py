"""Regression test for server.py's _usable_student_name guard.

Run with: python test_student_name_sanitization.py
No pytest dependency -- this repo has no existing test runner, so this uses plain asserts and a
small pass/fail harness, matching test_pyq_extraction.py's own pattern.

Covers the fix where /chat's name_context would address a student by whatever raw student_name
the caller sent, even when that was actually their phone number or email (the profile-display
fallback chat.html/chatStore.tsx use when no real display name is set) -- that's a data-leak-
shaped mistake, not a personalization touch, so the server must refuse to use it regardless of
what any given caller sends.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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


def test_usable_student_name():
    print("\n=== _usable_student_name ===")
    cases = [
        ("9876543210", "", "bare phone number"),
        ("+919876543210", "", "phone number with country code"),
        ("+91 98765 43210", "", "phone number with spaces"),
        ("(987) 654-3210", "", "phone number with punctuation"),
        ("student@example.com", "", "email address"),
        ("Aarav Sharma", "Aarav Sharma", "real display name"),
        ("Priya", "Priya", "single-word real name"),
        ("", "", "empty string"),
        ("   ", "", "whitespace only"),
        (None, "", "None"),
        ("  Rohan Verma  ", "Rohan Verma", "real name with surrounding whitespace is trimmed"),
    ]
    for raw, expected, label in cases:
        result = server._usable_student_name(raw)
        check(f"{label}: {raw!r} -> {expected!r}", result == expected, detail=f"got {result!r}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_usable_student_name()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
