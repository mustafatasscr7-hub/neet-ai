"""chat.html's plan display, Claude-style: Settings > Plan shows only the plan name and, under
it, "Active until <date>" when the plan has an end date -- never a top-of-chat banner, dismissible
or otherwise. Once a plan's end date has passed, GET /plan/status already reports the effective
plan as "free" (server-side, see server.py's own tests), so the student simply sees the Free plan
with the site's normal Upgrade button, exactly like any other free student.

This replaces the two banners (a "5 days before the end" warning and a one-time "your plan ended"
notice) an earlier version of this feature added and this change removes outright, per Claude's
own site: calm end-date text in Settings, no banners, no dismiss memory.

Drives the real chat.html entirely offline: a background static file server (no FastAPI/
Supabase/model calls) plus an in-page mock for client.auth.getSession() and window.fetch's
/plan/status response, covering the three windows a banner would have appeared in (5 days out,
the last day, and after the end) plus the no-end-date case. Makes no real network or model call,
needs no .env.

Checks:
1. An active plan with an end date 5 days out: Settings shows "Active until <date>"; neither
   banner element exists in the DOM at all (the feature was removed, not just hidden).
2. An active plan on its last day (days_left 0, the exact boundary the old "ends today" banner
   covered): same -- "Active until <date>", no banner.
3. A lapsed plan (GET /plan/status reporting plan="free" with ended_recently=true, exactly what a
   plan that ended yesterday looks like): Settings shows Free, the site's normal "Upgrade to Pro"
   button, and no "Active until" line -- no ended notice anywhere on the page.
4. A paid plan with no end date at all: "Active until" is not shown (unchanged pre-existing
   behavior, still correct after the removal).

Run with: python test_chat_plan_display_ui.py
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


def install_session_and_plan_mock(page, plan_status_json):
    """Stubs client.auth.getSession() (a real session, no real Supabase call) and window.fetch's
    /plan/status response -- everything else gets a bland 200, same pattern
    install_delayed_chat_stream_mock in test_chat_unanswered_reload_ui.py uses for /chat."""
    page.evaluate(
        """(planStatus) => {
            client.auth.getSession = async () => ({
                data: { session: { user: { id: 'fake-uid' }, access_token: 'fake-token' } }
            });
            window.fetch = async (url, opts) => {
                const u = String(url);
                if (u.includes('/plan/status')) {
                    return new Response(JSON.stringify(planStatus), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                if (u.includes('/usage/summary')) {
                    return new Response(JSON.stringify({
                        pdf_limits: { max_mb: 5, max_pages: 30 },
                        today: { tokens_used: 0, budget: 950000, percent_used: 0, blocked: false, reset_in_seconds: 3600 }
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
            };
        }""",
        plan_status_json,
    )


def no_banner_elements_exist(page):
    return page.evaluate(
        "!document.getElementById('planEndingBanner') && !document.getElementById('planEndedBanner')"
    )


def open_settings_plan_panel(page):
    page.evaluate("openSettings()")
    page.wait_for_timeout(150)
    page.evaluate("showSettingsSection('plan')")
    page.wait_for_timeout(150)
    return page.evaluate("document.getElementById('settingsContent')?.innerText || ''")


def close_settings(page):
    page.evaluate("typeof closeSettingsModal === 'function' && closeSettingsModal()")


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 25700
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(color_scheme="dark").new_page()
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof refreshUsageBanner === 'function'", timeout=15000)

            print("\n# [1] Active Pro plan, end date 5 days out -- the old banner's own trigger window")
            install_session_and_plan_mock(page, {
                "plan": "pro", "expires_at": "2027-02-03T18:30:00+00:00", "expires_on": "2027-02-03",
                "days_left": 5, "ended_recently": False, "ended_plan": None, "ended_on": None,
            })
            page.evaluate("refreshUsageBanner()")
            page.wait_for_timeout(300)
            check("no banner element exists in the DOM at all", no_banner_elements_exist(page))
            panel_text = open_settings_plan_panel(page)
            check("Settings shows Pro Plan", "Pro Plan" in panel_text, panel_text)
            check("Settings shows the real end date", "3 Feb 2027" in panel_text, panel_text)
            close_settings(page)

            print("\n# [2] Active Pro plan on its LAST day (days_left 0) -- the old 'ends today' boundary")
            install_session_and_plan_mock(page, {
                "plan": "pro", "expires_at": "2027-01-29T18:30:00+00:00", "expires_on": "2027-01-29",
                "days_left": 0, "ended_recently": False, "ended_plan": None, "ended_on": None,
            })
            page.evaluate("refreshUsageBanner()")
            page.wait_for_timeout(300)
            check("still no banner element on the plan's last day", no_banner_elements_exist(page))
            panel_text = open_settings_plan_panel(page)
            check("Settings still shows Pro Plan", "Pro Plan" in panel_text, panel_text)
            check("Settings shows the last-day date", "29 Jan 2027" in panel_text, panel_text)
            close_settings(page)

            print("\n# [3] A lapsed plan (GET /plan/status already reports effective plan=free) -- plain Free, normal Upgrade, no ended notice")
            install_session_and_plan_mock(page, {
                "plan": "free", "expires_at": None, "expires_on": None,
                "days_left": None, "ended_recently": True, "ended_plan": "pro", "ended_on": "2027-01-28",
            })
            page.evaluate("refreshUsageBanner()")
            page.wait_for_timeout(300)
            check("no banner element for a lapsed plan either", no_banner_elements_exist(page))
            header_upgrade_visible = page.evaluate("getComputedStyle(document.getElementById('headerUpgradeBtn')).display") != "none"
            check("the site's normal header Upgrade button is visible, same as any free student", header_upgrade_visible)
            panel_text = open_settings_plan_panel(page)
            check("Settings shows plain Free", "Free" in panel_text and "Pro Plan" not in panel_text, panel_text)
            check("Settings shows the normal Upgrade to Pro button", "Upgrade to Pro" in panel_text, panel_text)
            check("no stray 'Active until' line for a lapsed plan", "Active until" not in panel_text, panel_text)
            check("no 'ended' wording anywhere on the page", "ended" not in page.evaluate("document.body.innerText").lower())
            close_settings(page)

            print("\n# [4] Paid plan with no end date at all -- unchanged: no 'Active until' line, still no banner")
            install_session_and_plan_mock(page, {
                "plan": "max", "expires_at": None, "expires_on": None,
                "days_left": None, "ended_recently": False, "ended_plan": None, "ended_on": None,
            })
            page.evaluate("refreshUsageBanner()")
            page.wait_for_timeout(300)
            check("no banner element for a no-end-date plan", no_banner_elements_exist(page))
            panel_text = open_settings_plan_panel(page)
            check("Settings shows Max Plan", "Max Plan" in panel_text, panel_text)
            check("no 'Active until' line when there's no end date", "Active until" not in panel_text, panel_text)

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
