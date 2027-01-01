"""Regression test for vercel.json's header rules (perf task 4): every path still gets the same
security headers it did before adding Cache-Control rules for /assets/ and first-party .js/.css
files, and chat.html's own stricter/looser header differences (frame-ancestors 'self' vs 'none',
etc.) are unchanged. Reimplements just enough of Vercel's path matching (anchored regex per
`source` -- no external path-to-regexp dependency) to resolve, for a representative set of real
paths, which header blocks apply and what the final merged header set is.

Run with: python test_vercel_headers.py
Offline, no network -- reads vercel.json from disk only.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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


BASE = os.path.dirname(os.path.abspath(__file__))
SECURITY_KEYS = {"X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy", "Permissions-Policy", "Content-Security-Policy"}

# Vercel's `source` values here are path-to-regexp-with-embedded-regex; each is translated to an
# equivalent anchored Python regex covering exactly the syntax actually used in this file (a
# literal path, a `:name(regex)` capture, or a bare `(regex)` group) -- not a general
# path-to-regexp reimplementation.
_SOURCE_TRANSLATIONS = {
    r"/(admin-[a-z0-9-]+|contractor-[a-z0-9-]+)\.html": r"^/(admin-[a-z0-9-]+|contractor-[a-z0-9-]+)\.html$",
    r"/:path((?!chat\.html$).*)": r"^/(?!chat\.html$).*$",
    r"/.well-known/apple-app-site-association": r"^/\.well-known/apple-app-site-association$",
    r"/assets/(.*)": r"^/assets/.*$",
    r"/(.*)\.(js|css)": r"^/.*\.(js|css)$",
    r"/chat.html": r"^/chat\.html$",
}


def matching_blocks(vercel, path):
    blocks = []
    for rule in vercel["headers"]:
        source = rule["source"]
        pattern = _SOURCE_TRANSLATIONS.get(source)
        assert pattern is not None, f"unrecognized vercel.json source pattern (add a translation): {source!r}"
        if re.match(pattern, path):
            blocks.append(rule)
    return blocks


def merged_headers(vercel, path):
    """Later-matching blocks' values win for a repeated key, matching Vercel's own documented
    "later rules can override earlier ones for the same header key" merge behavior."""
    merged = {}
    for block in matching_blocks(vercel, path):
        for h in block["headers"]:
            merged[h["key"]] = h["value"]
    return merged


def test_every_path_still_gets_every_security_header():
    print("\n# Every representative path still gets all 5 security headers, none dropped")
    vercel = json.load(open(os.path.join(BASE, "vercel.json"), encoding="utf-8"))
    paths = [
        "/pyqbank.html", "/mocktest.html", "/personalised-test.html", "/savedquestions.html",
        "/mockresults.html", "/scoreboard.html", "/login.html", "/index.html",
        "/theme.js", "/i18n.js", "/chat.app.js", "/chat.app.css", "/scrollbar.css",
        "/assets/logo.svg", "/assets/favicon.ico", "/assets/fonts/OpenDyslexic-Regular.woff",
        "/api-device.js",
    ]
    for path in paths:
        headers = merged_headers(vercel, path)
        missing = SECURITY_KEYS - set(headers)
        check(f"{path}: no security header missing", not missing, (path, missing, headers))


def test_chat_html_keeps_its_own_distinct_frame_policy():
    print("\n# chat.html: frame-ancestors 'self'/SAMEORIGIN (iframe-embeddable), unlike every other path")
    vercel = json.load(open(os.path.join(BASE, "vercel.json"), encoding="utf-8"))
    chat = merged_headers(vercel, "/chat.html")
    check("chat.html: X-Frame-Options is SAMEORIGIN, not DENY", chat.get("X-Frame-Options") == "SAMEORIGIN", chat)
    check("chat.html: CSP frame-ancestors is 'self', not 'none'", "frame-ancestors 'self'" in chat.get("Content-Security-Policy", ""), chat)

    other = merged_headers(vercel, "/pyqbank.html")
    check("every other page: X-Frame-Options is DENY", other.get("X-Frame-Options") == "DENY", other)
    check("every other page: CSP frame-ancestors is 'none'", "frame-ancestors 'none'" in other.get("Content-Security-Policy", ""), other)


def test_csp_core_protections_unchanged():
    print("\n# CSP still has its core protections (same-origin scripts, no object embeds, etc.)")
    vercel = json.load(open(os.path.join(BASE, "vercel.json"), encoding="utf-8"))
    for path in ("/pyqbank.html", "/chat.html", "/chat.app.js"):
        csp = merged_headers(vercel, path).get("Content-Security-Policy", "")
        check(f"{path}: script-src still same-origin + only the one trusted CDN", "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net" in csp, csp)
        check(f"{path}: object-src still 'none'", "object-src 'none'" in csp, csp)
        check(f"{path}: base-uri/form-action still 'self'", "base-uri 'self'" in csp and "form-action 'self'" in csp, csp)


def test_csp_connect_src_has_both_backend_hosts():
    print("\n# connect-src still allows both the old Railway host and the new api.neet-ai.com custom domain")
    vercel = json.load(open(os.path.join(BASE, "vercel.json"), encoding="utf-8"))
    for path in ("/pyqbank.html", "/chat.html"):
        csp = merged_headers(vercel, path).get("Content-Security-Policy", "")
        check(f"{path}: connect-src still allows the old Railway host",
              "https://neet-ai-production.up.railway.app" in csp, csp)
        check(f"{path}: connect-src allows the new api.neet-ai.com custom domain",
              "https://api.neet-ai.com" in csp, csp)


def test_new_cache_rules_are_additive_only():
    print("\n# The new /assets/ and .js/.css Cache-Control rules add Cache-Control (and the site-wide hidden-mode X-Robots-Tag), no other security header")
    vercel = json.load(open(os.path.join(BASE, "vercel.json"), encoding="utf-8"))
    for source in ("/assets/(.*)", "/(.*)\\.(js|css)"):
        rule = next(r for r in vercel["headers"] if r["source"] == source)
        keys = {h["key"] for h in rule["headers"]}
        check(f"{source}: only sets Cache-Control/X-Robots-Tag, no security header", keys == {"Cache-Control", "X-Robots-Tag"}, keys)

    check("/assets/: not content-hashed filenames -> the shorter, revalidate-friendly policy, not immutable",
          merged_headers(vercel, "/assets/logo.svg")["Cache-Control"] == "public, max-age=86400, stale-while-revalidate=604800")
    check("first-party .js/.css: still max-age=0, must-revalidate (unchanged -- not versioned)",
          merged_headers(vercel, "/chat.app.js")["Cache-Control"] == "public, max-age=0, must-revalidate")
    check("chat.app.css gets the same .css rule",
          merged_headers(vercel, "/chat.app.css")["Cache-Control"] == "public, max-age=0, must-revalidate")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_every_path_still_gets_every_security_header()
    test_chat_html_keeps_its_own_distinct_frame_policy()
    test_csp_core_protections_unchanged()
    test_csp_connect_src_has_both_backend_hosts()
    test_new_cache_rules_are_additive_only()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
