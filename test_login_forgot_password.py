"""Regression/feature test for login.html's new "Forgot password?" flow.

Covers: the link and step appear; resetPasswordForEmail is called with a redirectTo that
resolves to this page's own origin + '/reset-password.html' (so production, staging and a
Vercel preview each send students back to their own site); the exact same neutral message is
shown whether Supabase reports success, an unrelated error, or a network failure (never an
account-enumeration oracle); a 429 (rate-limited) response gets its own message instead and
does NOT start the cooldown; the 60s cooldown disables/relabels the button and re-enables it
after the countdown runs out; no password/email is ever written to the console; Hindi strings
exist; and the rest of login.html's sign-in/sign-up toggle still works.

Drives the real login.html entirely offline via a background static file server. The Supabase
JS CDN script still loads for real (same as every other page), but `client.auth.*` methods are
monkey-patched from the test side after load -- same pattern test_chat_pdf_attach_home_screen.py
already uses for `client.auth.getSession`. No real Supabase/network call is ever made, no .env
needed.

Run with: .venv/Scripts/python.exe test_login_forgot_password.py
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


def install_reset_mock(page):
    """Monkey-patches the real client's resetPasswordForEmail, capturing every call into
    window.__resetCalls and resolving with whatever window.__resetMockResult() currently
    returns (default: success)."""
    page.evaluate("""() => {
        window.__resetCalls = [];
        window.__resetMockResult = () => ({ error: null });
        client.auth.resetPasswordForEmail = async (email, opts) => {
            window.__resetCalls.push({ email, redirectTo: opts && opts.redirectTo });
            return window.__resetMockResult();
        };
    }""")


def set_mock_result(page, result_js):
    page.evaluate(f"() => {{ window.__resetMockResult = () => ({result_js}); }}")


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 27000
    httpd, thread = serve(HERE, port)
    login_url = f"http://127.0.0.1:{port}/login.html"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # ---- 1. The link and step appear, prefilled from the email field ----
            print("\n# The 'Forgot password?' link appears under the password field, and opens a prefilled step")
            page = browser.new_context(color_scheme="dark").new_page()
            page.goto(login_url)
            page.wait_for_selector("#forgotPasswordLink", state="visible")
            check("link is visible on the sign-in view", page.is_visible("#forgotPasswordLink"))
            page.fill("#emailInput", "student@example.com")
            page.click("#forgotPasswordLink")
            check("forgotPasswordView is now shown", page.is_visible("#forgotPasswordView"))
            check("defaultView is hidden", not page.is_visible("#defaultView"))
            check("the reset email box is prefilled from the sign-in email field",
                  page.input_value("#resetEmailInput") == "student@example.com")

            page.click("#resetBackBtn")
            check("'Back to sign in' returns to the default view", page.is_visible("#defaultView"))
            check("forgotPasswordView is hidden again", not page.is_visible("#forgotPasswordView"))

            # Hidden on the sign-up side (a referral code makes sense there, not a password reset)
            page.click("#toggleLink")
            check("the link is hidden while signing up", not page.is_visible("#forgotPasswordLink"))
            page.click("#toggleLink")
            check("the link reappears back on sign-in", page.is_visible("#forgotPasswordLink"))

            # ---- 2. Local validation: never calls Supabase for an empty/invalid email ----
            print("\n# Local email validation runs before ever calling Supabase")
            page.click("#forgotPasswordLink")
            install_reset_mock(page)
            page.fill("#resetEmailInput", "")
            page.click("#sendResetLinkBtn")
            check("empty email shows a validation error", page.is_visible("#errorMsg"))
            check("Supabase was never called for an empty email", page.evaluate("window.__resetCalls.length") == 0)
            page.fill("#resetEmailInput", "not-an-email")
            page.click("#sendResetLinkBtn")
            check("an email without '@' shows a validation error", page.is_visible("#errorMsg"))
            check("Supabase was never called for an invalid email", page.evaluate("window.__resetCalls.length") == 0)

            # ---- 3. redirectTo resolves dynamically to THIS origin + /reset-password.html ----
            print("\n# redirectTo always resolves to window.location.origin + '/reset-password.html', never a hardcoded host")
            page.fill("#resetEmailInput", "student@example.com")
            page.click("#sendResetLinkBtn")
            page.wait_for_function("window.__resetCalls.length > 0")
            expected_redirect = page.evaluate("window.location.origin") + "/reset-password.html"
            call = page.evaluate("window.__resetCalls[0]")
            check("redirectTo matches this origin's /reset-password.html", call["redirectTo"] == expected_redirect, call)
            check("the email actually typed was passed through", call["email"] == "student@example.com")

            # Same check again on a SECOND origin (different port = different origin) to prove
            # it's computed per-origin, not just coincidentally right once.
            port2 = port + 1
            httpd2, thread2 = serve(HERE, port2)
            try:
                page2 = browser.new_context(color_scheme="dark").new_page()
                page2.goto(f"http://127.0.0.1:{port2}/login.html")
                page2.click("#forgotPasswordLink")
                install_reset_mock(page2)
                page2.fill("#resetEmailInput", "student@example.com")
                page2.click("#sendResetLinkBtn")
                page2.wait_for_function("window.__resetCalls.length > 0")
                expected2 = page2.evaluate("window.location.origin") + "/reset-password.html"
                call2 = page2.evaluate("window.__resetCalls[0]")
                check("a different origin gets its OWN redirectTo, not the first origin's",
                      call2["redirectTo"] == expected2 and call2["redirectTo"] != call["redirectTo"], call2)
                page2.close()
            finally:
                httpd2.shutdown()
                thread2.join(timeout=5)

            # ---- 4. The neutral message is identical for success, an unrelated error, and a network failure ----
            print("\n# The exact same neutral message is shown for success, a generic error, and a thrown/network failure")
            neutral_text = None
            for label, mock_setup in [
                ("success", "() => { window.__resetMockResult = () => ({ error: null }); }"),
                ("unrelated/generic error (must not leak account existence)",
                 "() => { window.__resetMockResult = () => ({ error: { status: 400, message: 'some internal detail' } }); }"),
            ]:
                pg = browser.new_context(color_scheme="dark").new_page()
                pg.goto(login_url)
                pg.click("#forgotPasswordLink")
                install_reset_mock(pg)
                pg.evaluate(mock_setup)
                pg.fill("#resetEmailInput", "student@example.com")
                pg.click("#sendResetLinkBtn")
                pg.wait_for_selector("#successMsg", state="visible")
                text = pg.inner_text("#successMsg")
                check(f"[{label}] success message is shown, not the raw error", text and "student@example.com" not in text, text)
                check(f"[{label}] the raw error message is never shown", "internal detail" not in text, text)
                if neutral_text is None:
                    neutral_text = text
                else:
                    check(f"[{label}] message text is IDENTICAL to the success case (no enumeration oracle)", text == neutral_text, text)
                pg.close()

            # A thrown/network failure (resetPasswordForEmail itself rejects) also stays neutral
            pg3 = browser.new_context(color_scheme="dark").new_page()
            pg3.goto(login_url)
            pg3.click("#forgotPasswordLink")
            pg3.evaluate("""() => {
                window.__resetCalls = [];
                client.auth.resetPasswordForEmail = async () => { throw new TypeError('Failed to fetch'); };
            }""")
            pg3.fill("#resetEmailInput", "student@example.com")
            pg3.click("#sendResetLinkBtn")
            pg3.wait_for_selector("#successMsg", state="visible")
            text3 = pg3.inner_text("#successMsg")
            check("[network failure] the same neutral message is still shown", text3 == neutral_text, text3)
            pg3.close()

            # ---- 5. A 429 shows a friendly rate-limit message instead, and does NOT start a cooldown ----
            print("\n# A 429 response shows a friendly rate-limit message and leaves the button usable")
            pg4 = browser.new_context(color_scheme="dark").new_page()
            pg4.goto(login_url)
            pg4.click("#forgotPasswordLink")
            install_reset_mock(pg4)
            set_mock_result(pg4, "{ error: { status: 429, message: 'rate limited' } }")
            pg4.fill("#resetEmailInput", "student@example.com")
            pg4.click("#sendResetLinkBtn")
            pg4.wait_for_selector("#errorMsg", state="visible")
            rate_text = pg4.inner_text("#errorMsg")
            check("a rate-limit-specific message is shown (not the neutral success message)",
                  rate_text and rate_text != neutral_text, rate_text)
            check("the button is NOT left disabled/in cooldown after a rate limit", not pg4.is_disabled("#sendResetLinkBtn"))
            pg4.close()

            # ---- 6. 60s cooldown: disables + relabels the button, then re-enables after it runs out ----
            print("\n# The Send button goes into a visible 60s cooldown after a successful send, then re-enables")
            pg5 = browser.new_context(color_scheme="dark").new_page()
            pg5.clock.install()
            pg5.goto(login_url)
            pg5.click("#forgotPasswordLink")
            install_reset_mock(pg5)
            original_label = pg5.inner_text("#sendResetLinkBtn")
            pg5.fill("#resetEmailInput", "student@example.com")
            pg5.click("#sendResetLinkBtn")
            pg5.wait_for_selector("#successMsg", state="visible")
            check("button is disabled right after sending", pg5.is_disabled("#sendResetLinkBtn"))
            cooldown_text = pg5.inner_text("#sendResetLinkBtn")
            check("button shows a visible countdown (contains '60')", "60" in cooldown_text, cooldown_text)
            pg5.clock.run_for(65000)
            check("button re-enables once the 60s cooldown runs out", not pg5.is_disabled("#sendResetLinkBtn"))
            check("button label is restored", pg5.inner_text("#sendResetLinkBtn") == original_label, pg5.inner_text("#sendResetLinkBtn"))
            pg5.close()

            # ---- 7. The email is never written to the console ----
            print("\n# The email address is never logged to the console")
            pg6 = browser.new_context(color_scheme="dark").new_page()
            console_msgs = []
            pg6.on("console", lambda m: console_msgs.append(m.text))
            pg6.goto(login_url)
            pg6.click("#forgotPasswordLink")
            install_reset_mock(pg6)
            pg6.fill("#resetEmailInput", "student@example.com")
            pg6.click("#sendResetLinkBtn")
            pg6.wait_for_selector("#successMsg", state="visible")
            check("no console message contains the email address", not any("student@example.com" in m for m in console_msgs), console_msgs)
            pg6.close()

            # ---- 8. Hindi strings exist for the whole flow ----
            print("\n# Hindi translations exist for the new strings")
            pg7 = browser.new_context(color_scheme="dark").new_page()
            pg7.add_init_script("localStorage.setItem('neet_lang', 'hi')")
            pg7.goto(login_url)
            link_text_hi = pg7.inner_text("#forgotPasswordLink")
            check("forgot-password link is in Hindi, not English", link_text_hi not in ("Forgot password?", ""), link_text_hi)
            pg7.click("#forgotPasswordLink")
            send_btn_hi = pg7.inner_text("#sendResetLinkBtn")
            check("Send button is in Hindi", send_btn_hi not in ("Send reset link", ""), send_btn_hi)
            back_btn_hi = pg7.inner_text("#resetBackBtn")
            check("Back-to-sign-in link is in Hindi", back_btn_hi not in ("← Back to sign in", ""), back_btn_hi)
            pg7.close()

            # ---- 9. Login page behaviour otherwise unchanged (quick smoke check) ----
            print("\n# Existing sign-in/sign-up toggle still behaves as before")
            pg8 = browser.new_context(color_scheme="dark").new_page()
            pg8.goto(login_url)
            check("submit button starts as 'Sign In'", pg8.inner_text("#submitBtn") == "Sign In")
            pg8.click("#toggleLink")
            check("toggling to sign-up changes the submit button", pg8.inner_text("#submitBtn") == "Sign Up")
            check("referral field appears on sign-up", pg8.is_visible("#referralCodeInput"))
            pg8.close()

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
