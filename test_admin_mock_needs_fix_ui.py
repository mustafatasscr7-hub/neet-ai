"""UI test for admin-pdf-review.html's "Needs fix" queue: since this view deliberately shows
every uploader's mock needs_fix rows (unlike the contractor's own scoped queue, see
test_contractor_needs_fix_scope.py), the admin needs to see WHO uploaded each row and be able to
narrow the list to one uploader at a time. Covers:
  * each card shows its own uploader's name ("Uploaded by <name>");
  * a row with no uploader_name (a legacy/pre-migration row) shows a clear fallback, not "null"
    or a blank;
  * the uploader filter tabs narrow the visible cards to one uploader, and "All uploaders" shows
    every row again.

Drives the real admin-pdf-review.html entirely offline, same mechanism as
test_admin_pdf_review_needs_review_ui.py: a background static file server, every non-127.0.0.1
domain blocked, and window.fetch mocked for GET /admin/mock-needs-fix (admin-pdf-review.html
calls the API directly at its absolute API_BASE, not through a same-origin proxy, so the mock
matches on the parsed pathname the same way test_contractor_needs_fix_ui.py's does).

Run with: python test_admin_mock_needs_fix_ui.py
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


def row(id_, *, question, mock_position, uploader_name):
    return {
        "id": id_, "subject": "Physics", "chapter": "Synthetic Chapter", "class": 12, "year": 2020,
        "question": question, "option_a": "A", "option_b": "B", "option_c": "C", "option_d": "D",
        "correct_answer": "A", "has_diagram": False, "diagram_url": None,
        "option_a_diagram_url": None, "option_b_diagram_url": None, "option_c_diagram_url": None,
        "option_d_diagram_url": None, "review_status": "needs_fix", "review_note": "Synthetic note",
        "reviewed_at": None, "uploaded_at": None, "batch_id": None,
        "source": "mock", "mock_name": "Synthetic Mock 1", "mock_position": mock_position,
        "uploader_name": uploader_name,
    }


ROWS = [
    row("11111111-1111-1111-1111-111111111111", question="Admin's question", mock_position=1, uploader_name="Admin"),
    row("22222222-2222-2222-2222-222222222222", question="Contractor's question", mock_position=2,
        uploader_name="Mr. Md Moniruzzaman"),
    row("33333333-3333-3333-3333-333333333333", question="Legacy question with no uploader", mock_position=3,
        uploader_name=None),
]

MOCK_FETCH = """(rows) => {
    window.fetch = async (url, opts) => {
        const u = new URL(String(url), window.location.href);
        const json = (body) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
        if (u.pathname === '/admin/mock-needs-fix') {
            return json({ rows, total: rows.length,
                mocks: [{ mock_name: 'Synthetic Mock 1', total: rows.length, Physics: rows.length, Chemistry: 0, Biology: 0 }] });
        }
        return json({});
    };
}"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 50300
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context()
            ctx.add_init_script("sessionStorage.setItem('admin_key', 'test-admin-key');")
            ctx.add_init_script(f"({MOCK_FETCH})({json.dumps(ROWS)});")
            page = ctx.new_page()
            page.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
            page.goto(f"http://127.0.0.1:{port}/admin-pdf-review.html", wait_until="domcontentloaded")
            page.wait_for_function("typeof openNeedsFixQueue === 'function'", timeout=15000)

            print("\n# Opening the queue and drilling into the mock shows every uploader's name on its own card")
            page.evaluate("openNeedsFixQueue();")
            page.wait_for_selector("#needsFixMocksList .nf-mock-row", timeout=5000)
            page.click("#needsFixMocksList .nf-mock-row")
            page.wait_for_selector("#nf-card-11111111-1111-1111-1111-111111111111", timeout=5000)
            admin_card = page.text_content("#nf-card-11111111-1111-1111-1111-111111111111")
            contractor_card = page.text_content("#nf-card-22222222-2222-2222-2222-222222222222")
            legacy_card = page.text_content("#nf-card-33333333-3333-3333-3333-333333333333")
            check("Admin's card shows 'Uploaded by Admin'", "Uploaded by Admin" in admin_card, admin_card)
            check("the contractor's card shows their real name",
                  "Uploaded by Mr. Md Moniruzzaman" in contractor_card, contractor_card)
            check("a row with no uploader_name shows a clear fallback, not blank/null",
                  "Uploaded by Unknown uploader" in legacy_card, legacy_card)

            print("\n# The uploader filter narrows the cards list to just that uploader")
            tabs_text = page.text_content("#needsFixUploaderTabs")
            check("tabs include All uploaders plus each real name and the unknown bucket",
                  "All uploaders" in tabs_text and "Admin" in tabs_text
                  and "Mr. Md Moniruzzaman" in tabs_text and "(unknown)" in tabs_text, tabs_text)
            page.click("#needsFixUploaderTabs >> text=Admin")
            page.wait_for_function(
                "!document.getElementById('nf-card-22222222-2222-2222-2222-222222222222')", timeout=5000)
            check("Admin's card is still visible",
                  page.query_selector("#nf-card-11111111-1111-1111-1111-111111111111") is not None)
            check("the contractor's card is hidden while filtered to Admin",
                  page.query_selector("#nf-card-22222222-2222-2222-2222-222222222222") is None)
            check("the legacy (unknown-uploader) card is also hidden",
                  page.query_selector("#nf-card-33333333-3333-3333-3333-333333333333") is None)

            print("\n# Switching back to 'All uploaders' shows every card again")
            page.click("#needsFixUploaderTabs >> text=All uploaders")
            page.wait_for_selector("#nf-card-22222222-2222-2222-2222-222222222222", timeout=5000)
            check("all three cards are back",
                  page.query_selector("#nf-card-11111111-1111-1111-1111-111111111111") is not None
                  and page.query_selector("#nf-card-22222222-2222-2222-2222-222222222222") is not None
                  and page.query_selector("#nf-card-33333333-3333-3333-3333-333333333333") is not None)
            page.close()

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
