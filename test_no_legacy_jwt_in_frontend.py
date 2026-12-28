"""Regression test for the sb_publishable key migration (see supabase.js / the 11 pages that used
to embed the legacy anon JWT inline): no html/js file served to the browser may embed an anon-role
or service_role Supabase JWT, and no file (frontend or backend) may put a publishable or secret
key inside an Authorization: Bearer header -- both new key formats are rejected outright by
Supabase if ever sent that way, and only belong in the "apikey" header.

A JWT is flagged by decoding its middle (payload) segment and checking the "role" claim, not by
matching a key length/cutoff -- so it generalizes to a future user-session JWT appearing in the
same files without false-flagging it (a real user access token's role is "authenticated", never
"anon"/"service_role").

Run with: python test_no_legacy_jwt_in_frontend.py
"""
import base64
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SKIP_DIRS = {"node_modules", ".git", "venv", "__pycache__", ".pytest_cache"}

JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
NEW_KEY_RE = re.compile(r"sb_(publishable|secret)_[A-Za-z0-9_-]+")
AUTH_BEARER_RE = re.compile(r"Authorization[^\n]{0,20}Bearer[^\n]{0,80}", re.IGNORECASE)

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


def _iter_files(exts):
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn.endswith(exts):
                yield os.path.join(dirpath, fn)


def _jwt_role(token):
    try:
        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        return payload.get("role", "")
    except Exception:
        return ""


def find_frontend_jwt_violations():
    violations = []
    for path in _iter_files((".html", ".js")):
        with open(path, encoding="utf-8", errors="ignore") as f:
            text = f.read()
        for m in JWT_RE.finditer(text):
            role = _jwt_role(m.group())
            if role in ("anon", "service_role"):
                rel = os.path.relpath(path, ROOT)
                line_no = text.count("\n", 0, m.start()) + 1
                violations.append((rel, line_no, role))
    return violations


def find_new_key_bearer_violations():
    violations = []
    for path in _iter_files((".html", ".js", ".py")):
        with open(path, encoding="utf-8", errors="ignore") as f:
            text = f.read()
        for m in AUTH_BEARER_RE.finditer(text):
            snippet = m.group()
            if NEW_KEY_RE.search(snippet):
                rel = os.path.relpath(path, ROOT)
                line_no = text.count("\n", 0, m.start()) + 1
                violations.append((rel, line_no, snippet.strip()))
    return violations


def test_no_anon_or_service_role_jwt_in_frontend():
    violations = find_frontend_jwt_violations()
    check("no anon-role or service_role JWT embedded in any html/js file",
          not violations,
          "; ".join(f"{rel}:{line} (role={role})" for rel, line, role in violations))


def test_no_publishable_or_secret_key_as_bearer():
    violations = find_new_key_bearer_violations()
    check("no sb_publishable_/sb_secret_ key is ever sent inside an Authorization: Bearer header",
          not violations,
          "; ".join(f"{rel}:{line} ({snippet!r})" for rel, line, snippet in violations))


def test_detector_does_not_flag_a_user_session_jwt():
    # Sanity check on the detector itself: a real Supabase user-session JWT (role "authenticated")
    # pasted into one of these files must never be flagged -- only anon/service_role should be.
    def _fake_jwt(role):
        header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode()
        payload = base64.urlsafe_b64encode(json.dumps({"role": role}).encode()).rstrip(b"=").decode()
        return f"{header}.{payload}.signature"

    authed = _fake_jwt("authenticated")
    anon = _fake_jwt("anon")
    check("a role=authenticated JWT is not flagged", _jwt_role(authed) != "anon" and _jwt_role(authed) != "service_role")
    check("a role=anon JWT IS detected by the role check", _jwt_role(anon) == "anon")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_no_anon_or_service_role_jwt_in_frontend()
    test_no_publishable_or_secret_key_as_bearer()
    test_detector_does_not_flag_a_user_session_jwt()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
