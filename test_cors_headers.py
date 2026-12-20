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

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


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


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_headers_and_methods_allowed()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
