"""UI test for contractor-pdf-review.html's "Needs fix" tab: the header button shows a count
badge as soon as the page loads (not just after opening the panel), the panel lists the
contractor's own needs_fix row with the admin's note shown prominently, the "Done - send
back for review" button posts the fix and resubmits it, and the badge reports PYQ and Mock
counts side by side rather than only whichever source is currently active.

Drives the real contractor-pdf-review.html entirely offline, same harness as
test_admin_pyq_review_gate_ui.py/test_pyq_mark_duplicate_ui.py: a background static file server,
every external domain blocked, window.fetch mocked for every endpoint this page calls on load --
falling back to an empty 200 for anything this file doesn't care about.

Run with: python test_contractor_needs_fix_ui.py
"""
import http.server
import json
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


QUESTION_ID = "22222222-2222-2222-2222-222222222222"
NOTE = "auto: blank option without picture (audit 2026-12-31)"

# Mocks window.fetch for every endpoint this page touches on load, plus the ones under test.
# State lives on `window.__state`, mutated from Python via page.evaluate -- same convention as
# test_admin_pyq_review_gate_ui.py's own MOCK_FETCH.
MOCK_FETCH = """(initialState) => {
    window.__state = initialState;
    window.__calls = [];
    window.fetch = async (url, opts) => {
        const u = new URL(String(url), window.location.href);
        const path = u.pathname;
        window.__calls.push({ path, method: (opts && opts.method) || 'GET', body: opts && opts.body ? JSON.parse(opts.body) : null });
        const json = (body, status) => new Response(JSON.stringify(body), { status: status || 200, headers: { 'Content-Type': 'application/json' } });
        if (path === '/api/contractor-pdf-review/verify') return json({ uploader_names: ['Mr. Md Moniruzzaman'] });
        if (path === '/api/admin/pdf-review-config') return json({ hindi_uploads_enabled: true });
        if (path === '/api/contractor/pyq-needs-fix') {
            return json({
                rows: window.__state.needsFixRows, pending_count: 0, resubmitted_count: 0,
                needs_fix_count_pyq: window.__state.needsFixCountPyq ?? 0,
                needs_fix_count_mock: window.__state.needsFixCountMock ?? 0,
            });
        }
        if (path.startsWith('/api/contractor/pyq-fix/')) return json(window.__state.fixResponse);
        return json({});
    };
}"""

NEEDS_FIX_ROW = {
    "id": QUESTION_ID, "subject": "Physics", "chapter": "Thermodynamics", "class": 12, "year": 2021,
    "question": "An ideal gas undergoes an adiabatic change.", "option_a": "", "option_b": "Rises",
    "option_c": "Falls", "option_d": "Stays the same", "correct_answer": "b",
    "review_note": NOTE, "fix_count": 1, "source": "pyq",
}


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 50200
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            def new_page(state):
                ctx = browser.new_context()
                ctx.add_init_script("sessionStorage.setItem('admin_key', 'test-contractor-key');")
                # The mock must be in place BEFORE the page's own top-level script runs its
                # `if (adminKey) enterDashboard()` auto-login (which fires loadFixList()
                # synchronously on load) -- an init script runs at the start of every new
                # document, ahead of the real page's own <script> tags, unlike page.evaluate()
                # after goto() returns (which would already be too late for this one).
                ctx.add_init_script(f"({MOCK_FETCH})({json.dumps(state)});")
                pg = ctx.new_page()
                pg.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
                pg.goto(f"http://127.0.0.1:{port}/contractor-pdf-review.html", wait_until="domcontentloaded")
                pg.wait_for_function("typeof openFixList === 'function'", timeout=15000)
                return pg

            print("\n# The 'Needs fix' badge shows a real count as soon as the page loads, no click needed")
            page = new_page({"needsFixRows": [NEEDS_FIX_ROW], "fixResponse": {"updated": {**NEEDS_FIX_ROW, "review_status": "pending"}}})
            page.wait_for_function(
                "window.__calls.some(c => c.path === '/api/contractor/pyq-needs-fix')", timeout=5000)
            badge_text = page.text_content("#fixListBtn")
            check("the header button already shows the real count before anything is clicked",
                  "1" in badge_text, badge_text)

            print("\n# Opening the panel shows the row with the admin's note prominent, and the renamed button")
            page.click("#fixListBtn")
            page.wait_for_selector(f"#fix-card-{QUESTION_ID}", state="visible", timeout=5000)
            card_text = page.text_content(f"#fix-card-{QUESTION_ID}")
            check("the reviewer's note is shown", NOTE in card_text, card_text)
            check("the button reads 'Done - send back for review'", "Done - send back for review" in card_text, card_text)

            print("\n# Clicking it posts the fix and resubmits (status goes back to pending)")
            page.fill(f"#fix-option_a-{QUESTION_ID}", "A fixed option text")
            page.click(f"#fix-card-{QUESTION_ID} .save-btn")
            page.wait_for_function(
                f"window.__calls.some(c => c.path === '/api/contractor/pyq-fix/{QUESTION_ID}' && c.method === 'PATCH')", timeout=5000)
            call = next(c for c in page.evaluate("window.__calls") if c["path"] == f"/api/contractor/pyq-fix/{QUESTION_ID}")
            check("posted the edited option", call["body"].get("option_a") == "A fixed option text", call)
            page.wait_for_selector(f"#fix-card-{QUESTION_ID}", state="visible", timeout=5000)
            after_text = page.text_content(f"#fix-card-{QUESTION_ID}")
            check("the card now shows the resubmitted confirmation", "waiting for review" in after_text.lower(), after_text)
            page.close()

            print("\n# The badge shows BOTH counts at once (PYQ and Mock), even while only the PYQ tab is open")
            page2 = new_page({
                "needsFixRows": [NEEDS_FIX_ROW], "fixResponse": {}, "needsFixCountPyq": 1, "needsFixCountMock": 3,
            })
            page2.wait_for_function(
                "window.__calls.some(c => c.path === '/api/contractor/pyq-needs-fix')", timeout=5000)
            badge_text2 = page2.text_content("#fixListBtn")
            check("shows the PYQ count", "PYQ 1" in badge_text2, badge_text2)
            check("shows the Mock count too, without switching the Content type toggle", "Mock 3" in badge_text2, badge_text2)
            page2.close()

            print(f"\n{len(_passed)} passed, {len(_failed)} failed")
            if _failed:
                print("FAILED:")
                for label in _failed:
                    print(f"  - {label}")
            return len(_failed) == 0
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ok = main()
    sys.exit(0 if ok else 1)
