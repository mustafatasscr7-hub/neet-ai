"""Regression/feature test for the new reset-password.html page.

Covers: a valid recovery link (the real Supabase PASSWORD_RECOVERY event, fired through the real
implicit-grant hash-parsing code path with only the one real network call -- GET .../auth/v1/user
-- intercepted) shows the "set a new password" form; an expired/invalid link (#error=... in the
hash, exactly as Supabase appends it) shows the expired state and offers a way back into
login.html's forgot-password step; a bare visit with no token at all falls back to the same
expired state once the no-event timeout elapses; saving shows success and mismatch/empty
validation errors; the recovery tokens are stripped from the URL and never show up in any
console log; and Hindi strings exist.

Drives the real reset-password.html via a background static file server. The Supabase JS CDN
script loads for real, and so does the REAL hash-parsing/PASSWORD_RECOVERY logic inside it --
only the network call that real logic makes (fetching the user for the access token) is faked
via Playwright's page.route, the same way a real recovery link's token would resolve against the
real backend. No real Supabase project, email inbox or .env is needed.

Run with: .venv/Scripts/python.exe test_reset_password_page.py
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


def fulfil_fake_user(route):
    route.fulfill(
        status=200,
        content_type="application/json",
        body='{"id":"fake-user-id","aud":"authenticated","email":"student@example.com","role":"authenticated"}',
    )


def recovery_hash():
    return "#access_token=fake-access-token&refresh_token=fake-refresh-token&expires_in=3600&token_type=bearer&type=recovery"


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 28000
    httpd, thread = serve(HERE, port)
    base_url = f"http://127.0.0.1:{port}/reset-password.html"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # ---- 1. A valid recovery link shows the "set a new password" form ----
            print("\n# A valid recovery link (real PASSWORD_RECOVERY flow, faked user lookup) shows the password form")
            page = browser.new_context(color_scheme="dark").new_page()
            page.route("**/auth/v1/user*", fulfil_fake_user)
            console_msgs = []
            page.on("console", lambda m: console_msgs.append(m.text))
            page.goto(base_url + recovery_hash())
            page.wait_for_selector("#formView", state="visible", timeout=10000)
            check("the password form is shown for a valid recovery link", page.is_visible("#formView"))
            check("the verifying/loading view is gone", not page.is_visible("#verifyingView"))
            check("the expired view is NOT shown", not page.is_visible("#expiredView"))
            check("recovery tokens are stripped from the URL hash", page.evaluate("location.hash") == "")
            check("no access/refresh token ever landed in a console log",
                  not any("fake-access-token" in m or "fake-refresh-token" in m for m in console_msgs), console_msgs)

            # ---- 2. Saving: validation, then a successful update redirects to chat.html ----
            print("\n# Save-password validation, then a successful save shows success and redirects")
            page.click("#saveBtn")
            check("empty passwords show a validation error", page.is_visible("#errorMsg"))
            page.fill("#newPasswordInput", "NewPass123")
            page.fill("#confirmPasswordInput", "DoesNotMatch")
            page.click("#saveBtn")
            mismatch_text = page.inner_text("#errorMsg")
            check("mismatched passwords show a mismatch error", page.is_visible("#errorMsg"), mismatch_text)

            page.evaluate("""() => {
                window.__updateUserCalls = [];
                client.auth.updateUser = async (attrs) => {
                    window.__updateUserCalls.push(attrs);
                    return { error: null };
                };
            }""")
            page.clock.install()
            page.fill("#confirmPasswordInput", "NewPass123")
            page.click("#saveBtn")
            page.wait_for_selector("#successView", state="visible", timeout=10000)
            call = page.evaluate("window.__updateUserCalls[0]")
            check("updateUser was called with the new password", call == {"password": "NewPass123"}, call)  # pragma: allowlist secret -- dummy test value
            check("success view is shown after saving", page.is_visible("#successView"))
            page.clock.run_for(3000)
            page.wait_for_url("**/chat.html*", timeout=10000)
            check("redirected to chat.html after a moment", "chat.html" in page.url)
            check("the new password was never written to any console log",
                  not any("NewPass123" in m for m in console_msgs), console_msgs)
            page.close()

            # ---- 3. A real Supabase rejection (e.g. too-short password) shows its own message ----
            print("\n# A real updateUser rejection shows Supabase's own error, same as sign-up's own error handling")
            page2 = browser.new_context(color_scheme="dark").new_page()
            page2.route("**/auth/v1/user*", fulfil_fake_user)
            page2.goto(base_url + recovery_hash())
            page2.wait_for_selector("#formView", state="visible", timeout=10000)
            page2.evaluate("""() => {
                client.auth.updateUser = async () => ({ error: { message: 'Password should be at least 6 characters.' } });
            }""")
            page2.fill("#newPasswordInput", "abc")
            page2.fill("#confirmPasswordInput", "abc")
            page2.click("#saveBtn")
            page2.wait_for_selector("#errorMsg", state="visible")
            err_text = page2.inner_text("#errorMsg")
            check("Supabase's own rejection message is shown verbatim", "6 characters" in err_text, err_text)
            check("still on the form, not bounced to success", page2.is_visible("#formView"))
            page2.close()

            # ---- 4. An expired/invalid link (#error=... exactly as Supabase appends it) ----
            print("\n# An expired/invalid recovery link shows the expired state and strips the hash")
            page3 = browser.new_context(color_scheme="dark").new_page()
            page3.goto(base_url + "#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired")
            page3.wait_for_selector("#expiredView", state="visible", timeout=10000)
            check("expired view is shown immediately for a #error= link", page3.is_visible("#expiredView"))
            check("the form is never shown for an error link", not page3.is_visible("#formView"))
            check("the error hash is stripped from the URL", page3.evaluate("location.hash") == "")
            page3.click("#requestNewLinkBtn")
            page3.wait_for_url("**/login.html*forgot=1*", timeout=10000)
            check("'Request a new link' sends the student back into login.html's forgot-password step",
                  "login.html" in page3.url and "forgot=1" in page3.url, page3.url)
            page3.close()

            # ---- 5. No token at all (direct visit): falls back to expired once the timeout elapses ----
            print("\n# Visiting the page directly, with no recovery token, falls back to the expired state")
            page4 = browser.new_context(color_scheme="dark").new_page()
            page4.clock.install()
            page4.goto(base_url)
            check("starts on the verifying view", page4.is_visible("#verifyingView"))
            page4.clock.run_for(5000)
            check("falls back to expired once no PASSWORD_RECOVERY event ever arrives", page4.is_visible("#expiredView"))
            page4.close()

            # ---- 6. Hindi strings exist ----
            print("\n# Hindi translations exist for the reset-password page")
            page5 = browser.new_context(color_scheme="dark").new_page()
            page5.add_init_script("localStorage.setItem('neet_lang', 'hi')")
            page5.route("**/auth/v1/user*", fulfil_fake_user)
            page5.goto(base_url + recovery_hash())
            page5.wait_for_selector("#formView", state="visible", timeout=10000)
            heading_hi = page5.inner_text("#formView .title")
            check("the 'set a new password' heading is in Hindi", heading_hi not in ("Set a new password", ""), heading_hi)
            save_btn_hi = page5.inner_text("#saveBtn")
            check("the Save button is in Hindi", save_btn_hi not in ("Save password", ""), save_btn_hi)
            page5.close()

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
