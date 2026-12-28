"""Regression test for the sb_secret/sb_publishable key migration: Supabase's newer
"sb_secret_..."/"sb_publishable_..." key formats are rejected outright if ever sent as
"Authorization": f"Bearer ...", so both the service key and the anon key must only ever be sent
in the "apikey" header (server.py's service_headers()/anon_headers() helpers, and each standalone
script's own small header dict). Fails if a service key OR SUPABASE_KEY is ever put back into an
Authorization: Bearer header in server.py, or if a service key is put back into one in any of the
16 standalone scripts that talk to Supabase with the service key.

A USER's own access-token Authorization header (e.g. f"Bearer {token}", f"Bearer
{session['access_token']}") is a completely different credential and must never be flagged --
this only looks for a Supabase key-ish name sitting inside an Authorization: Bearer construction.

In server.py there is no longer any legitimate exception: every anon-role call now goes through
anon_headers()/ANON_HEADERS (apikey only), so both "service_key" and "supabase_key" are checked
there. In the 16 standalone scripts, there is no separate anon-key concept: whichever single key
variable each one holds (often named plain SUPABASE_KEY) IS the service key, so both
"service_key" and "supabase_key" are checked for those files too.

ONE deliberate exception: storage_headers() (used by every Supabase Storage call -- Storage,
unlike REST/RPC, 400s without an Authorization header present, confirmed directly against this
project, and does not reject the service key sent this way the way Edge Functions' verify_jwt
platform check does). That single construction carries an explicit "storage-api-requires-this-
header" marker comment on its line; any OTHER occurrence, with or without the marker, still fails
this test -- the marker is checked for correctness below (test_storage_headers_is_the_only_allowed_exception),
not trusted blindly.

Run with: python test_no_service_key_bearer.py
"""
import os
import re
import sys

import pytest
from conftest import assert_no_new_check_failures

ROOT = os.path.dirname(os.path.abspath(__file__))

SERVER_FILE = "server.py"
SCRIPT_FILES = [
    "chat_uploads_orphan_report.py", "fix_mock_sqrt_leak.py", "migrate_chat_uploads_private.py",
    "migrate_referral_codes.py", "scan_math_delimiters.py", "scan_solution_cache.py",
    "load_ncert_section_keywords.py", "load_ncert_sections.py", "ncert_figure_caption_noise_scan.py",
    "ncert_ingest.py", "ncert_rechunk_v2.py", "process_ncert.py", "process_pyq_vision.py",
    "scan_ncert_flip_pairs.py", "seed_personalised_tests.py", "tag_chapters.py",
]

SERVER_KEY_NAME_RE = re.compile(r"service_key|supabase_key", re.IGNORECASE)
SCRIPT_KEY_NAME_RE = re.compile(r"service_key|supabase_key", re.IGNORECASE)

# One logical "Authorization": f"Bearer {NAME}" (or 'Bearer ' + NAME) construction always sits on
# a single line in this codebase -- [^\n] keeps the match from reaching into an unrelated
# Authorization header much further down the file.
AUTH_BEARER_RE = re.compile(r"Authorization[^\n]{0,20}Bearer[^\n]{0,60}", re.IGNORECASE)

# storage_headers() is the one deliberate exception (see module docstring) -- a hit whose own
# source line carries this exact marker is set aside as "allowed" instead of a violation, but
# test_storage_headers_is_the_only_allowed_exception below still checks there's exactly one, that
# it's in server.py, and that it actually sits inside storage_headers(), so the marker can't be
# used to quietly wave through some other, unrelated construction.
ALLOW_MARKER = "storage-api-requires-this-header"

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
    """Same pytest-visibility gap as test_answer_quality_fixes.py -- without this, pytest reports
    every test_* function here as PASSED regardless of what check() recorded, since none of them
    use a bare assert. This test file's own check() failures (e.g. the two diagram-upload
    endpoints that put the service key into Authorization: Bearer before storage_headers()
    existed) went undetected under pytest for exactly this reason."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


def find_violations():
    violations, allowed = [], []
    for rel in [SERVER_FILE] + SCRIPT_FILES:
        path = os.path.join(ROOT, rel)
        if not os.path.exists(path):
            violations.append((rel, 0, "file not found -- SCRIPT_FILES is stale"))
            continue
        with open(path, encoding="utf-8") as f:
            text = f.read()
        lines = text.split("\n")
        name_re = SERVER_KEY_NAME_RE if rel == SERVER_FILE else SCRIPT_KEY_NAME_RE
        for m in AUTH_BEARER_RE.finditer(text):
            snippet = m.group()
            if name_re.search(snippet):
                line_no = text.count("\n", 0, m.start()) + 1
                if ALLOW_MARKER in lines[line_no - 1]:
                    allowed.append((rel, line_no, snippet.strip()))
                else:
                    violations.append((rel, line_no, snippet.strip()))
    return violations, allowed


def test_no_service_key_as_bearer():
    violations, _ = find_violations()
    check("no service key sent as Authorization: Bearer anywhere scanned (besides the one allowed exception)",
          not violations,
          "; ".join(f"{rel}:{line} ({snippet!r})" for rel, line, snippet in violations))


def test_storage_headers_is_the_only_allowed_exception():
    _, allowed = find_violations()
    check("exactly one allowed exception found", len(allowed) == 1, allowed)
    if len(allowed) != 1:
        return
    rel, line_no, snippet = allowed[0]
    check("the allowed exception is in server.py", rel == SERVER_FILE, rel)
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        lines = f.read().split("\n")
    # The nearest preceding "def NAME(" above the marked line is the function it actually sits
    # inside -- confirms the marker is attached to storage_headers() itself, not copy-pasted onto
    # some other construction elsewhere that happens to carry the same comment text.
    enclosing_def = None
    for line in reversed(lines[:line_no - 1]):
        dm = re.match(r"def (\w+)\(", line)
        if dm:
            enclosing_def = dm.group(1)
            break
    check("the allowed exception sits inside storage_headers()", enclosing_def == "storage_headers", enclosing_def)
    check("the allowed exception actually uses SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_KEY" in snippet, snippet)


def test_user_jwt_bearer_not_flagged():
    # Sanity check on the detector itself, not the real files: a plain user-token Authorization
    # header must never match either name pattern.
    sample = 'headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {token}"}'
    hits = [m.group() for m in AUTH_BEARER_RE.finditer(sample) if SERVER_KEY_NAME_RE.search(m.group())]
    check("a user-token Bearer header is never flagged by the server.py pattern", not hits, str(hits))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_no_service_key_as_bearer()
    test_storage_headers_is_the_only_allowed_exception()
    test_user_jwt_bearer_not_flagged()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
