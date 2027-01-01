"""Regression test for login.html's Google OAuth sign-in: the redirectTo Supabase is given must
resolve to this page's own origin + '/chat.html', never a hardcoded host -- the same rule
test_login_forgot_password.py already enforces for resetPasswordForEmail's own redirectTo
(section 3 there), mirrored here for the Google button (previously hardcoded to
'https://neet-ai-jet.vercel.app/chat.html', which broke sign-in on every other host: staging,
a Vercel preview, or local dev).

Drives the real login.html entirely offline via a background static file server. The Supabase JS
CDN script still loads for real, but client.auth.signInWithOAuth is monkey-patched before it is
ever called, so no real OAuth flow or network call happens.

Run with: .venv/Scripts/python.exe test_login_google_oauth_redirect.py
"""
import http.server
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


def serve(directory, port):
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=directory, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def install_oauth_mock(page):
    """Monkey-patches the real client's signInWithOAuth, capturing every call into
    window.__oauthCalls instead of starting a real OAuth redirect."""
    page.evaluate("""() => {
        window.__oauthCalls = [];
        client.auth.signInWithOAuth = async (opts) => {
            window.__oauthCalls.push(opts);
            return { error: null };
        };
    }""")


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 28000
    httpd, thread = serve(HERE, port)
    login_url = f"http://127.0.0.1:{port}/login.html"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # ---- redirectTo resolves dynamically to THIS origin + /chat.html ----
            print("\n# The Google button's redirectTo resolves to window.location.origin + '/chat.html', never a hardcoded host")
            page = browser.new_context(color_scheme="dark").new_page()
            page.goto(login_url)
            install_oauth_mock(page)
            page.click("#googleBtn")
            page.wait_for_function("window.__oauthCalls.length > 0")
            expected_redirect = page.evaluate("window.location.origin") + "/chat.html"
            call = page.evaluate("window.__oauthCalls[0]")
            check("provider is still 'google'", call["provider"] == "google", call)
            check("redirectTo matches this origin's /chat.html", call["options"]["redirectTo"] == expected_redirect, call)
            page.close()

            # Same check again on a SECOND origin (different port = different origin) to prove
            # it's computed per-origin, not just coincidentally right once.
            port2 = port + 1
            httpd2, thread2 = serve(HERE, port2)
            try:
                page2 = browser.new_context(color_scheme="dark").new_page()
                page2.goto(f"http://127.0.0.1:{port2}/login.html")
                install_oauth_mock(page2)
                page2.click("#googleBtn")
                page2.wait_for_function("window.__oauthCalls.length > 0")
                expected2 = page2.evaluate("window.location.origin") + "/chat.html"
                call2 = page2.evaluate("window.__oauthCalls[0]")
                check("a different origin gets its OWN redirectTo, not the first origin's",
                      call2["options"]["redirectTo"] == expected2 and call2["options"]["redirectTo"] != call["options"]["redirectTo"], call2)
                page2.close()
            finally:
                httpd2.shutdown()
                thread2.join(timeout=5)

            browser.close()
    finally:
        httpd.shutdown()
        thread.join(timeout=5)

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
