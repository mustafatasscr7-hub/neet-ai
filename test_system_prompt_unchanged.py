"""Regression test for server.py's SYSTEM_PROMPT: pins the runtime string's sha256/length so any
future edit that changes the prompt's actual text fails loudly here instead of silently shipping
a different system prompt.

Deliberately re-pinned on 2026-12-23 for the answer-quality fix pass: SYSTEM_PROMPT grew two new
pieces of intended content -- the student-safety classification branch (checked before the main
academic/conversational classification check, item B) and the assertion-reason/"none of
these"/"all of the above"/multiple-correct clause on the options-format rule (item H). This is a
deliberate re-pin to the new content, not a weakening of the check -- it still fails on any
UNINTENDED future edit to the prompt text, same as before.

Re-pinned again the same day for a content-safety audit: the conversational branch grew explicit
romantic-roleplay / illegal-or-dangerous-activity / jailbreak-override handling (the self-harm
case right above it, item B, already had its own explicit handling from the earlier re-pin and was
left untouched).

Run with: python test_system_prompt_unchanged.py
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import conftest  # noqa: F401  -- sets dummy provider-key env vars before server.py's module load
import server

# Captured from server.SYSTEM_PROMPT on the commit that added the roleplay/illegal-activity/
# jailbreak-override rules -- see the module docstring above.
EXPECTED_SHA256 = "456dac6648f858c3b2559d4b6fc92d344df8388529a03f66737ca5f9bf5c43bb"  # pragma: allowlist secret -- a content hash, not a credential
EXPECTED_LENGTH = 54863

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


def test_system_prompt_byte_identical():
    print("\n# SYSTEM_PROMPT is byte-identical to before the escaping fix")
    actual = server.SYSTEM_PROMPT
    actual_hash = hashlib.sha256(actual.encode("utf-8")).hexdigest()
    check("length matches the value captured before the fix", len(actual) == EXPECTED_LENGTH,
          f"len={len(actual)} expected={EXPECTED_LENGTH}")
    check("sha256 matches the value captured before the fix", actual_hash == EXPECTED_SHA256,
          f"got={actual_hash} expected={EXPECTED_SHA256}")
    # The two backslash sequences the fix targeted must still decode to a literal backslash
    # followed by the paren -- i.e. the escaping, not the characters themselves, changed.
    check("the literal '\\(' from the LaTeX-delimiter example is still present", "\\(" in actual)
    check("the literal '\\)' from the LaTeX-delimiter example is still present", "\\)" in actual)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_system_prompt_byte_identical()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
