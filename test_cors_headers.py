"""Regression test: every request header and HTTP method this site's own pages send to this API
must be in CORSMiddleware's allow_headers/allow_methods, or a real browser's preflight 400s before
the request body is ever sent (see server.py's CORSMiddleware comment block for two cases this
caught: X-Request-Id missing after the /chat retry change, PUT missing since /me/settings shipped).

Scans every .html/.js file (outside node_modules, which is vendored SDK code that talks to
Supabase directly, not this API) for header names and methods used in fetch() calls, then checks
each against the live CORSMiddleware config pulled from server.app.user_middleware -- so this
fails the moment a new header or method is added to a page without a matching CORS update.

Run with: python test_cors_headers.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import conftest  # noqa: F401  -- sets dummy provider-key env vars before server.py's module load
import server
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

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


ROOT = os.path.dirname(os.path.abspath(__file__))
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv"}

# Headers Supabase's own SDK (auth-js/realtime-js/etc.) sends straight to supabase.co, not to
# this API -- not this server's CORS problem even where a page's own source mentions them.
SUPABASE_SDK_HEADERS = {"x-client-info", "x-phoenix-authtoken", "x-supabase-api-version"}

# Catches 'X-Foo': ... object-literal headers, headers.set('X-Foo', ...) and headers.has('X-Foo')
# -- all ways this codebase adds a request header -- but not res.headers.get('X-Foo'), which reads
# a RESPONSE header (that's what expose_headers governs, not allow_headers) and would otherwise
# false-positive on X-Cache. Fixed-width lookbehind, so Python's re accepts it.
HEADER_RE = re.compile(r"""(?<!headers\.get\()['"](X-[A-Za-z-]+)['"]""")
METHOD_RE = re.compile(r"""method\s*:\s*['"]([A-Z]+)['"]""")


def scan_site_files():
    headers_found, methods_found = set(), set()
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if not (fn.endswith(".html") or fn.endswith(".js")):
                continue
            path = os.path.join(dirpath, fn)
            with open(path, encoding="utf-8", errors="ignore") as f:
                text = f.read()
            for h in HEADER_RE.findall(text):
                if h.lower() not in SUPABASE_SDK_HEADERS:
                    headers_found.add(h)
            for m in METHOD_RE.findall(text):
                methods_found.add(m)
    return headers_found, methods_found


def get_cors_kwargs():
    for m in server.app.user_middleware:
        if m.cls is CORSMiddleware:
            return m.kwargs
    raise AssertionError("CORSMiddleware not found on server.app")


def test_headers_and_methods_allowed():
    print("\n# Every X-* header / HTTP method the site's own fetch() calls send is CORS-allowed")
    headers_found, methods_found = scan_site_files()
    kwargs = get_cors_kwargs()
    allowed_headers = {h.lower() for h in kwargs["allow_headers"]}
    allowed_methods = set(kwargs["allow_methods"])

    check("found at least one custom header in the site (sanity check)", len(headers_found) > 0, str(headers_found))
    check("found at least one method in the site (sanity check)", len(methods_found) > 0, str(methods_found))

    for h in sorted(headers_found):
        check(f"header {h!r} is in allow_headers", h.lower() in allowed_headers, f"allow_headers={kwargs['allow_headers']}")
    for m in sorted(methods_found):
        check(f"method {m!r} is in allow_methods", m in allowed_methods, f"allow_methods={kwargs['allow_methods']}")
    # OPTIONS itself must stay allowed -- it's the preflight request, not a page-authored one.
    check("OPTIONS is in allow_methods", "OPTIONS" in allowed_methods, str(kwargs["allow_methods"]))


def test_production_site_origins_allowed():
    """The live production frontend now serves from the custom domain (www.neet-ai.com, with
    bare neet-ai.com 308-redirecting to it) alongside the original neet-ai-jet.vercel.app alias --
    added to allow_origins alongside it, not in place of it, since the vercel.app alias is still
    live and reachable. Checks the static config (cheap, exact) and then drives one real
    cross-origin request per origin through the whole ASGI app, the same way
    test_chat_status_header_exposed does, so a typo in allow_origins that the static check would
    still show as "present" (e.g. a scheme/trailing-slash mismatch CORSMiddleware itself rejects)
    doesn't pass silently."""
    print("\n# The live site's custom-domain origins are CORS-allowed")
    kwargs = get_cors_kwargs()
    allowed = set(kwargs["allow_origins"])
    for origin in ("https://neet-ai-jet.vercel.app", "https://neet-ai.com", "https://www.neet-ai.com"):
        check(f"{origin!r} is in allow_origins", origin in allowed, f"allow_origins={kwargs['allow_origins']}")

    client = TestClient(server.app)
    for origin in ("https://neet-ai.com", "https://www.neet-ai.com"):
        resp = client.post(
            "/chat",
            json={"text": "x" * (server.MAX_DOUBT_LENGTH + 1), "history": []},
            headers={"Origin": origin},
        )
        check(f"too-long-doubt request from {origin!r} actually reached the app (sanity check)", resp.status_code == 413, str(resp.status_code))
        check(f"Access-Control-Allow-Origin echoes {origin!r} back", resp.headers.get("access-control-allow-origin") == origin, str(dict(resp.headers)))


def test_chat_status_header_exposed():
    """allow_headers (checked above) governs REQUEST headers; it says nothing about whether a
    RESPONSE header a page reads via res.headers.get(...) is actually visible cross-origin -- that
    is expose_headers' job alone, and server.py's X-Chat-Status comment already documents this
    exact failure mode: without an expose_headers entry, response.headers.get('X-Chat-Status')
    silently returns null in a real browser even though the header is genuinely in the response.
    Drives a real request through the whole ASGI app (including CORSMiddleware) with an Origin
    header, the same way a real cross-origin browser call would, and reads the actual
    Access-Control-Expose-Headers response header back -- not just the static config. Uses a
    too-long doubt (413) so this is a real end-to-end /chat call that never reaches Supabase or a
    model provider: validate_doubt_length rejects it before either of those run."""
    print("\n# A real cross-origin /chat response exposes X-Chat-Status")
    client = TestClient(server.app)
    resp = client.post(
        "/chat",
        json={"text": "x" * (server.MAX_DOUBT_LENGTH + 1), "history": []},
        headers={"Origin": "https://neet-ai-jet.vercel.app"},
    )
    check("doubt-too-long request actually reached the app (sanity check)", resp.status_code == 413, str(resp.status_code))
    exposed = resp.headers.get("access-control-expose-headers", "")
    check("Access-Control-Expose-Headers is present on a real cross-origin /chat response", bool(exposed), str(dict(resp.headers)))
    check("Access-Control-Expose-Headers contains X-Chat-Status", "x-chat-status" in exposed.lower(), exposed)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_headers_and_methods_allowed()
    test_production_site_origins_allowed()
    test_chat_status_header_exposed()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
