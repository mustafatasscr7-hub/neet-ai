"""Regression tests for the two new deterministic message classifiers added alongside the chat
risk-fix pass: _looks_like_bare_continuation (skips NCERT retrieval for a bare follow-up/small-talk
turn rule 11 already tells the model to answer from the conversation above, never retrieval) and
_looks_like_correction_phrase (the single shared regex now backing both the image-redirect decision
and the general text-correction hint). Pure functions, no network/model calls.

Run with: python test_chat_retrieval_skip.py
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
        print(f"  FAIL: {label}  {detail}")


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    """Same pytest-visibility gap as test_answer_quality_fixes.py/test_no_service_key_bearer.py --
    without this, pytest reports every test_* function here as PASSED regardless of what
    check() recorded, since none of them use a bare assert."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


def test_looks_like_bare_continuation():
    print("\n# conservative on every axis: no prior context, a fresh attachment, or non-exact text all keep retrieval running")
    f = server._looks_like_bare_continuation
    check("no prior context -> never skip (first turn)", f("why", [], None, False) is False)
    check("fresh image attached -> never skip", f("why", ["img"], None, True) is False)
    check("fresh pdf attached -> never skip", f("why", [], "pdfdata", True) is False)
    check("exact phrase + prior context + no attachment -> skip", f("why", [], None, True) is True)
    check("trailing punctuation normalized", f("Why?", [], None, True) is True)
    check("Hinglish phrase matches", f("samjhao", [], None, True) is True)
    check("multi-word Hinglish phrase matches", f("aur batao", [], None, True) is True)
    check("a real question sharing a word is NOT an exact match -> retrieval still runs",
          f("why does osmosis happen", [], None, True) is False)
    check("a real question containing 'why' as a substring -> retrieval still runs",
          f("explain why ATP is used in respiration", [], None, True) is False)


def test_looks_like_correction_phrase():
    print("\n# one shared detector for both the image-redirect path and the general text-correction hint")
    g = server._looks_like_correction_phrase
    check("'no, I meant...' reads as a correction", g("no, I meant the second law") is True)
    check("'actually ...' reads as a correction", g("actually it is the mitochondria") is True)
    check("a plain new question is not a correction", g("What is the powerhouse of the cell") is False)
    check("overlong text is never treated as a correction", g("x" * 200) is False)
    check("empty text is never a correction", g("") is False)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_looks_like_bare_continuation()
    test_looks_like_correction_phrase()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
