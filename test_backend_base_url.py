"""Regression test for the production backend base-URL migration off Railway's default domain
(neet-ai-production.up.railway.app) onto the custom domain (https://api.neet-ai.com), plus the
Google OAuth sign-in redirect fix that went with it.

Checks every page/script that builds its own backend base URL (API_BASE, API_ORIGIN, or
login.html's separate AUTH_API_BASE) no longer hardcodes the old Railway literal, and that
login.html's Google OAuth redirectTo is built from window.location.origin rather than a
hardcoded host -- the same rule test_login_forgot_password.py already enforces for
resetPasswordForEmail's own redirectTo.

On main, every one of these hardcodes the custom domain directly (main only ever serves the
production hosts). On staging, the same files instead delegate to window.NEET_ENV.API_BASE
(env-config.js's own host-based switch between the production and staging backend) -- both are
accepted here as "migrated", since NEET_ENV.API_BASE itself resolves to the custom domain for
every non-staging host. Only the literal Railway domain counts as a regression.

Deliberately does NOT check contractor-pdf-review.html (its own, separate deployment: calls a
relative '/api' path proxied by contractor-pdf-review-vercel.json's own rewrite, untouched by
this migration) or server.py (CORS allow_origins lists the frontend origins allowed to call the
API, never the backend's own address, so nothing there needed to change; the old Railway host
keeps serving requests regardless of what the frontend's own base-URL constant says).

Offline, no network -- reads files from disk only.
Run with: python test_backend_base_url.py
"""
import os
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
OLD_RAILWAY_HOST = "https://neet-ai-production.up.railway.app"
NEW_API_HOST = "https://api.neet-ai.com"

# Every page/script whose own API_BASE/API_ORIGIN literal was migrated. login.html's separate
# AUTH_API_BASE is checked on its own below.
PAGES_WITH_OWN_BASE_URL = [
    "admin-dashboard.html", "admin-diagram-upload.html", "admin-mocktest-upload.html",
    "admin-ncert-content.html", "admin-pdf-review.html", "admin-pyq-preview.html",
    "admin-scanned-paste-parser.html", "diagram-library.html", "login.html",
    "mockresults.html", "mocktest.html", "personalised-test.html", "pricing.html",
    "pyqbank.html", "savedquestions.html", "scoreboard.html",
    "chat.app.js", "api-device.js", "sentry-init.js",
]


def read(name):
    with open(os.path.join(BASE, name), "r", encoding="utf-8") as f:
        return f.read()


def test_every_page_points_its_own_base_url_at_the_custom_domain():
    print("\n# Every page that builds its own backend base URL now points at api.neet-ai.com (directly, or via NEET_ENV)")
    for name in PAGES_WITH_OWN_BASE_URL:
        text = read(name)
        check(f"{name}: no longer hardcodes the Railway domain as its own base URL",
              OLD_RAILWAY_HOST not in text, name)
        check(f"{name}: hardcodes the custom domain, or delegates to NEET_ENV.API_BASE",
              NEW_API_HOST in text or "NEET_ENV.API_BASE" in text, name)


def test_login_auth_api_base_also_moved():
    print("\n# login.html's AUTH_API_BASE (separate from every other page's API_BASE) also moved")
    text = read("login.html")
    check("login.html: AUTH_API_BASE is the custom domain, or delegates to NEET_ENV.API_BASE",
          "const AUTH_API_BASE = 'https://api.neet-ai.com'" in text or "const AUTH_API_BASE = NEET_ENV.API_BASE" in text, text)


def test_oauth_redirect_is_dynamic_not_hardcoded():
    print("\n# The Google OAuth redirectTo is built from window.location.origin, never a hardcoded host")
    text = read("login.html")
    check("login.html: no hardcoded neet-ai-jet.vercel.app redirect literal remains",
          "redirectTo: 'https://neet-ai-jet.vercel.app/chat.html'" not in text, text)
    check("login.html: redirectTo is built from window.location.origin",
          "redirectTo: window.location.origin + '/chat.html'" in text, text)


def test_old_railway_host_still_live_in_ui_test_redirect_patches():
    print("\n# The UI test files that string-patch a page's own API_BASE line to a local test server target the current line, not the stale Railway one")
    ui_test_files = [
        "test_mock_add_defer_save.py", "test_mock_question_add_ui.py", "test_mock_remove_delete_ui.py",
        "test_mock_review_edit_no_revert.py", "test_mock_review_save_blank_fields.py",
        "test_mock_review_tabs_and_add_ui.py", "test_ncert_keyword_gen_ux_ui.py",
        "test_ncert_saveall_dirty_tracking_repro.py", "test_pdf_review_mock_tabs_and_add.py",
    ]
    for name in ui_test_files:
        text = read(name)
        targets_current_line = (
            f"const API_BASE = '{NEW_API_HOST}';" in text or "const API_BASE = NEET_ENV.API_BASE;" in text
        )
        check(f"{name}: patches the current API_BASE line, not the stale Railway literal",
              OLD_RAILWAY_HOST not in text and targets_current_line, name)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_every_page_points_its_own_base_url_at_the_custom_domain()
    test_login_auth_api_base_also_moved()
    test_oauth_redirect_is_dynamic_not_hardcoded()
    test_old_railway_host_still_live_in_ui_test_redirect_patches()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
