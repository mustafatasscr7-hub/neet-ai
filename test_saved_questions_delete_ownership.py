"""Regression test for savedquestions.html's deleteQuestion(): the client-side delete against
Supabase's saved_questions table used to filter only by .eq('id', id), relying entirely on RLS
to stop one user deleting another user's saved question by id. Fails if that ownership filter
(.eq('user_id', ...)) is ever removed from the delete call again.

Run with: python test_saved_questions_delete_ownership.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


def test_delete_call_filters_by_owner():
    print("\n# savedquestions.html: saved_questions delete is scoped to the current user")
    with open(os.path.join(ROOT, "savedquestions.html"), encoding="utf-8") as f:
        html = f.read()
    m = re.search(r"async function deleteQuestion\(id\) \{.*?\n    \}", html, re.DOTALL)
    check("found deleteQuestion()", m is not None)
    body = m.group(0) if m else ""
    check("fetches the current session before deleting", "getSession()" in body, body)
    delete_call = re.search(r"client\.from\('saved_questions'\)\.delete\(\)[^;]*;", body)
    check("found the saved_questions delete call", delete_call is not None, body)
    call_text = delete_call.group(0) if delete_call else ""
    check("delete call still filters by id", ".eq('id', id)" in call_text, call_text)
    check("delete call also filters by the current user's id (ownership, not just RLS)",
          "session.user.id" in call_text and ".eq('user_id'" in call_text, call_text)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_delete_call_filters_by_owner()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
