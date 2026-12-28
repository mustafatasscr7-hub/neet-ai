"""UI tests for admin-pyq-preview.html's Part 2 of the admin-upload review gate task: the
Processed PDFs popup's "Send to review" button (with its confirm dialog showing the real count)
and persistent "Undo send to review" bar, plus the Contractor Queue's "No chapter" badge.

Drives the real admin-pyq-preview.html entirely offline, same harness as
test_ncert_formula_image_ui.py/test_admin_pdf_review_hold_for_review_ui.py: a background static
file server, every external domain blocked, window.fetch mocked for every endpoint this page
calls (on load and on demand) -- falling back to an empty 200 for anything this file doesn't
care about, same convention as the formula tests' own MOCK_FORMULA_ENDPOINT.

Covers:
1. A Processed PDFs row shows "Send to review"; clicking it fetches the real count and shows a
   confirm naming that exact number; Cancel sends nothing; Continue sends it and the persistent
   undo bar then shows the count and filename.
2. The undo bar is also shown on a fresh popup open when the server already has something to
   undo (survives a reload, not just the moment right after a send).
3. Clicking "Undo send to review" calls the undo endpoint and the bar disappears once nothing is
   left to undo.
4. A 0-count PDF shows an alert and sends nothing.
5. questionCardHtml's "No chapter" badge: shown only in the Contractor Queue, only when chapter
   is empty; a real chapter, or the same empty chapter outside the Contractor Queue, never show it.

Run with: python test_admin_pyq_review_gate_ui.py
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


PDF_FILENAME = "28 Semiconductor Electronics.pdf"

# Mocks window.fetch for every endpoint this page touches. State (what the count/last-send
# endpoints currently answer) lives on `window.__state`, mutated from Python via page.evaluate so
# each test step can move the story forward (e.g. "now report a send has happened").
MOCK_FETCH = """(initialState) => {
    window.__state = initialState;
    window.__calls = [];
    const origFetch = window.fetch;
    window.fetch = async (url, opts) => {
        const u = new URL(String(url), window.location.href);
        const path = u.pathname;
        window.__calls.push({ path, method: (opts && opts.method) || 'GET', body: opts && opts.body ? JSON.parse(opts.body) : null });
        const json = (body, status) => new Response(JSON.stringify(body), { status: status || 200, headers: { 'Content-Type': 'application/json' } });
        if (path === '/admin/processed-pdfs') {
            return json({ pdfs: window.__state.pdfs, counts_unavailable: false, total: window.__state.pdfs.length,
                          offset: 0, limit: 50, has_more: false, gap_summary: {}, can_remove: true, updated_at: new Date().toISOString() });
        }
        if (path === '/admin/pyq-send-to-review-count') {
            return json({ count: window.__state.sendCount });
        }
        if (path === '/admin/pyq-send-to-review') {
            // A real send sets the undo slot itself, like the real server does -- so
            // refreshReviewGateUndoBar's own fetch, fired right after this one resolves, sees it
            // without this mock needing a separately-timed update from the Python side.
            const sentFilename = (opts && opts.body) ? JSON.parse(opts.body).source_pdf_filename : null;
            window.__state.last = window.__state.sendCount > 0
                ? { available: true, count: window.__state.sendCount, source_pdf_filename: sentFilename }
                : { available: false };
            return json({ count: window.__state.sendCount });
        }
        if (path === '/admin/pyq-send-to-review-last') {
            return json(window.__state.last);
        }
        if (path === '/admin/pyq-undo-send-to-review') {
            window.__state.last = { available: false };
            return json({ count: window.__state.sendCount });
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

    port = 8000 + (os.getpid() % 1000) + 50000
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            def new_page(state):
                ctx = browser.new_context()
                ctx.add_init_script("sessionStorage.setItem('admin_key', 'test-admin-key');")
                pg = ctx.new_page()
                pg.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
                pg.goto(f"http://127.0.0.1:{port}/admin-pyq-preview.html", wait_until="domcontentloaded")
                pg.wait_for_function("typeof openPdfHistory === 'function'", timeout=15000)
                pg.evaluate(MOCK_FETCH, state)
                return pg

            base_pdf_row = {"id": 1, "filename": PDF_FILENAME, "subject": "Physics", "status": "completed",
                             "questions_extracted": 21, "upload_date": "2026-12-20T10:00:00Z", "processed_at": "2026-12-20T10:05:00Z",
                             "counts": {"total": 21, "approved": 21, "pending": 0, "needs_fix": 0, "with_diagram": 0, "without_diagram": 21, "deleted": 0},
                             "uploader_name": None, "interrupted_reason": None, "deleted_reason": None}

            print("\n# Send to review: shows the button, confirms with the real count, sends, and the persistent undo bar appears")
            page = new_page({"pdfs": [dict(base_pdf_row)], "sendCount": 21, "sent": False, "last": {"available": False}})
            page.click("#pdfsToggleBtn")
            page.wait_for_selector(".pdf-history-send-review-btn", state="visible", timeout=5000)
            page.click(".pdf-history-send-review-btn")
            page.wait_for_function("window.__calls.some(c => c.path === '/admin/pyq-send-to-review-count')", timeout=5000)
            page.wait_for_selector(".confirm-modal-overlay", state="visible", timeout=5000)
            msg = page.text_content(".confirm-modal-message")
            check("the confirm dialog names the real count (21), fetched fresh, not a guess", "21 question" in msg, msg)
            check("the confirm dialog explains what happens", "hidden from students until approved" in msg, msg)

            page.click(".confirm-modal-ok")
            page.wait_for_function("window.__calls.some(c => c.path === '/admin/pyq-send-to-review' && c.method === 'POST')", timeout=5000)
            check("the send actually posted with the right filename", any(
                c["path"] == "/admin/pyq-send-to-review" and c["body"]["source_pdf_filename"] == PDF_FILENAME
                for c in page.evaluate("window.__calls")))

            page.wait_for_selector("#pdfReviewGateUndoBar", state="visible", timeout=5000)
            bar_text = page.text_content("#pdfReviewGateUndoBar")
            check("the undo bar shows the count", "21" in bar_text, bar_text)
            check("the undo bar names the filename", PDF_FILENAME in bar_text, bar_text)
            page.close()

            print("\n# Send to review: Cancel on the confirm sends nothing")
            page2 = new_page({"pdfs": [dict(base_pdf_row)], "sendCount": 5, "sent": False, "last": {"available": False}})
            page2.click("#pdfsToggleBtn")
            page2.wait_for_selector(".pdf-history-send-review-btn", state="visible", timeout=5000)
            page2.click(".pdf-history-send-review-btn")
            page2.wait_for_selector(".confirm-modal-overlay", state="visible", timeout=5000)
            page2.click(".confirm-modal-cancel")
            check("Cancel never posted a send", not any(c["path"] == "/admin/pyq-send-to-review" for c in page2.evaluate("window.__calls")))
            page2.close()

            print("\n# A 0-count PDF alerts and sends nothing")
            page3 = new_page({"pdfs": [dict(base_pdf_row)], "sendCount": 0, "sent": False, "last": {"available": False}})
            dialog_messages = []
            page3.on("dialog", lambda d: (dialog_messages.append(d.message), d.accept()))
            page3.click("#pdfsToggleBtn")
            page3.wait_for_selector(".pdf-history-send-review-btn", state="visible", timeout=5000)
            page3.click(".pdf-history-send-review-btn")
            page3.wait_for_function("window.__calls.some(c => c.path === '/admin/pyq-send-to-review-count')", timeout=5000)
            # alert() blocks the page until dismissed -- the "dialog" event (and this handler's
            # accept()) fires as soon as it opens, so polling for dialog_messages is enough; no
            # fixed sleep needed beyond giving that one microtask a moment to run.
            page3.wait_for_timeout(200)
            check("a 0-count PDF shows an alert naming there's nothing to send", any("nothing to send" in m for m in dialog_messages), dialog_messages)
            check("no confirm dialog (and so no send) ever happened for a 0-count PDF",
                  not any(c["path"] == "/admin/pyq-send-to-review" for c in page3.evaluate("window.__calls")))
            page3.close()

            print("\n# The undo bar also shows up on a fresh popup open when the server already has something to undo (survives a reload)")
            page4 = new_page({"pdfs": [dict(base_pdf_row)], "sendCount": 21, "sent": False,
                               "last": {"available": True, "count": 7, "source_pdf_filename": "04 Laws of Motion.pdf"}})
            page4.click("#pdfsToggleBtn")
            page4.wait_for_selector("#pdfReviewGateUndoBar", state="visible", timeout=5000)
            bar_text4 = page4.text_content("#pdfReviewGateUndoBar")
            check("a fresh popup open shows the already-pending undo, no send needed first", "7" in bar_text4 and "04 Laws of Motion.pdf" in bar_text4, bar_text4)

            print("\n# Clicking Undo calls the undo endpoint and the bar disappears")
            page4.click("#pdfReviewGateUndoBtn")
            page4.wait_for_function("window.__calls.some(c => c.path === '/admin/pyq-undo-send-to-review' && c.method === 'POST')", timeout=5000)
            page4.wait_for_selector("#pdfReviewGateUndoBar", state="hidden", timeout=5000)
            check("undo bar is gone once nothing is left to undo", not page4.is_visible("#pdfReviewGateUndoBar"))
            page4.close()

            print("\n# questionCardHtml: 'No chapter' badge only in the Contractor Queue, only when chapter is empty")
            page5 = new_page({"pdfs": [], "sendCount": 0, "sent": False, "last": {"available": False}})
            # parseWithMath (called by questionCardHtml for the question/option text) needs the
            # real page's own marked/DOMPurify/katex CDN scripts, which the external-domain block
            # above never lets through -- stubbed as plain pass-throughs here, since this test's
            # plain-text question has no math/markdown for them to actually do anything to.
            page5.evaluate("""() => {
                window.DOMPurify = { sanitize: (h) => h };
                window.marked = { parse: (h) => h };
                window.katex = { renderToString: (s) => s };
            }""")
            # A specific "q-warn" badge marker, not a loose "No chapter" text search -- this page
            # already has a DIFFERENT, pre-existing "No chapter tagged" q-flag warning (computeFlags)
            # that would otherwise collide with a plain substring check.
            BADGE = '<span class="q-warn">No chapter</span>'
            q_no_chapter = {"id": "q1", "subject": "Physics", "chapter": "", "question": "x?", "option_a": "a",
                             "option_b": "b", "option_c": "c", "option_d": "d", "correct_answer": "a", "year": 2021}
            q_with_chapter = dict(q_no_chapter, chapter="Semiconductor Electronics")
            html_contractor_no_chapter = page5.evaluate("(q) => { contractorMode = true; return questionCardHtml(q); }", q_no_chapter)
            check("Contractor Queue + empty chapter -> badge shown", BADGE in html_contractor_no_chapter, html_contractor_no_chapter)
            html_contractor_with_chapter = page5.evaluate("(q) => { contractorMode = true; return questionCardHtml(q); }", q_with_chapter)
            check("Contractor Queue + a real chapter -> no badge, chapter shown instead",
                  BADGE not in html_contractor_with_chapter and "Semiconductor Electronics" in html_contractor_with_chapter, html_contractor_with_chapter)
            html_plain_no_chapter = page5.evaluate("(q) => { contractorMode = false; return questionCardHtml(q); }", q_no_chapter)
            check("Outside the Contractor Queue, an empty chapter never shows the badge", BADGE not in html_plain_no_chapter, html_plain_no_chapter)
            page5.close()

            print(f"\n{len(_passed)} passed, {len(_failed)} failed")
            if _failed:
                print("FAILED:")
                for label in _failed:
                    print(f"  - {label}")
            return len(_failed) == 0
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
