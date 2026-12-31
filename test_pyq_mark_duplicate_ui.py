"""UI test for admin-pyq-preview.html's new "Mark duplicate" button on a pending-review card:
opens an in-page confirm box (never window.confirm), posts to /admin/pyq-mark-duplicate on
Confirm, and leaves the card untouched (reopenable) on Cancel or on a server-reported failure.

Drives the real admin-pyq-preview.html entirely offline, same harness as
test_admin_pyq_review_gate_ui.py: a background static file server, every external domain
blocked, window.fetch mocked for every endpoint this page calls on load -- falling back to an
empty 200 for anything this file doesn't care about. The one row under test is injected directly
into currentRows (bypassing the real /admin/pyq-search network call) the same way
test_admin_pyq_review_gate_ui.py injects a row straight into questionCardHtml, so this stays a
test of the button/box/endpoint wiring, not of the search/filter machinery.

Run with: python test_pyq_mark_duplicate_ui.py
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


QUESTION_ID = "11111111-1111-1111-1111-111111111111"

# Mocks window.fetch for every endpoint this page touches on load, plus the one endpoint under
# test. State (what /admin/pyq-mark-duplicate currently answers) lives on `window.__state`,
# mutated from Python via page.evaluate -- same convention as test_admin_pyq_review_gate_ui.py's
# own MOCK_FETCH.
MOCK_FETCH = """(initialState) => {
    window.__state = initialState;
    window.__calls = [];
    window.fetch = async (url, opts) => {
        const u = new URL(String(url), window.location.href);
        const path = u.pathname;
        window.__calls.push({ path, method: (opts && opts.method) || 'GET', body: opts && opts.body ? JSON.parse(opts.body) : null });
        const json = (body, status) => new Response(JSON.stringify(body), { status: status || 200, headers: { 'Content-Type': 'application/json' } });
        if (path === '/admin/pyq-search') return json({ rows: [], total: 0 });
        if (path === '/admin/pyq-mark-duplicate') return json(window.__state.markDuplicateResponse);
        return json({});
    };
}"""

BASE_ROW = {
    "id": QUESTION_ID, "subject": "Physics", "chapter": "Units and Measurements", "year": 2021,
    "question": "What is the SI unit of force?", "option_a": "Newton", "option_b": "Joule",
    "option_c": "Watt", "option_d": "Pascal", "correct_answer": "a", "review_status": "pending",
    "uploader_name": "Mr. Md Moniruzzaman", "reviewed": False,
}


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 50100
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            def new_page(mark_duplicate_response):
                ctx = browser.new_context()
                ctx.add_init_script("sessionStorage.setItem('admin_key', 'test-admin-key');")
                pg = ctx.new_page()
                pg.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
                pg.goto(f"http://127.0.0.1:{port}/admin-pyq-preview.html", wait_until="domcontentloaded")
                pg.wait_for_function("typeof openMarkDup === 'function'", timeout=15000)
                pg.evaluate(MOCK_FETCH, {"markDuplicateResponse": mark_duplicate_response})
                # parseWithMath (called by questionCardHtml for the question/option text) needs the
                # real page's own marked/DOMPurify/katex CDN scripts, which the external-domain
                # block above never lets through -- stubbed as plain pass-throughs, same as
                # test_admin_pyq_review_gate_ui.py's own "No chapter" badge section, since this
                # test's plain-text question/options have no math/markdown for them to act on.
                pg.evaluate("""() => {
                    window.DOMPurify = { sanitize: (h) => h };
                    window.marked = { parse: (h) => h };
                    window.katex = { renderToString: (s) => s };
                }""")
                # Inject the one row under test straight into the review queue's own state and
                # (re)render it, skipping the real /admin/pyq-search round trip entirely.
                pg.evaluate("""(row) => {
                    currentRows = [row];
                    totalRows = 1;
                    renderResults();
                }""", dict(BASE_ROW))
                return pg

            print("\n# Mark duplicate: shows an in-page confirm box (not window.confirm), Confirm posts and removes the card")
            page = new_page({"updated": [dict(BASE_ROW, review_status="rejected", reject_reason="duplicate (manual)")]})
            dialogs = []
            page.on("dialog", lambda d: dialogs.append(d.message) or d.dismiss())
            check("the button is present on the pending-review card", page.is_visible("text=Mark duplicate"))
            page.click("text=Mark duplicate")
            page.wait_for_selector(".q-note-box", state="visible", timeout=5000)
            check("no native browser dialog was used to open the confirm", dialogs == [], dialogs)
            box_text = page.text_content(".q-note-box")
            check("the box explains what Confirm does", "duplicate" in box_text.lower() and "hidden from students" in box_text.lower(), box_text)

            page.click(".q-note-box >> text=Confirm")
            page.wait_for_function(
                "window.__calls.some(c => c.path === '/admin/pyq-mark-duplicate' && c.method === 'POST')", timeout=5000)
            call = next(c for c in page.evaluate("window.__calls") if c["path"] == "/admin/pyq-mark-duplicate")
            check("posted with exactly this question's id, as a list", call["body"] == {"ids": [QUESTION_ID]}, call)
            check("still no native dialog was ever used", dialogs == [], dialogs)

            page.wait_for_function(f"!document.getElementById('q-card-{QUESTION_ID}')", timeout=5000)
            check("the card is gone from the queue once rejected (default filter hides rejected rows)",
                  not page.evaluate(f"!!document.getElementById('q-card-{QUESTION_ID}')"))
            page.close()

            print("\n# Mark duplicate: Cancel closes the box, sends nothing, and the card is untouched")
            page2 = new_page({"updated": []})
            page2.click("text=Mark duplicate")
            page2.wait_for_selector(".q-note-box", state="visible", timeout=5000)
            page2.click(".q-note-box >> text=Cancel")
            check("the confirm box is gone", page2.evaluate("!document.querySelector('.q-note-box')"))
            check("the button is back", page2.is_visible("text=Mark duplicate"))
            check("Cancel never posted anything", not any(c["path"] == "/admin/pyq-mark-duplicate" for c in page2.evaluate("window.__calls")))
            page2.close()

            print("\n# Mark duplicate: a server-reported failure alerts, re-enables Confirm, and leaves the card in place")
            page3 = new_page({"error": "Something went wrong"})
            dialogs3 = []
            page3.on("dialog", lambda d: (dialogs3.append(d.message), d.accept()))
            page3.click("text=Mark duplicate")
            page3.wait_for_selector(".q-note-box", state="visible", timeout=5000)
            page3.click(".q-note-box >> text=Confirm")
            page3.wait_for_function(
                "window.__calls.some(c => c.path === '/admin/pyq-mark-duplicate' && c.method === 'POST')", timeout=5000)
            page3.wait_for_timeout(200)  # let the alert()'s dialog handler (above) actually fire
            check("an alert names the failure", any("Mark duplicate failed" in m and "Something went wrong" in m for m in dialogs3), dialogs3)
            check("the card is still there (never removed on a failure)", page3.is_visible(f"#q-card-{QUESTION_ID}"))
            check("the Confirm button is re-enabled, label restored", page3.is_enabled(".q-note-box >> text=Confirm"))
            page3.close()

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
