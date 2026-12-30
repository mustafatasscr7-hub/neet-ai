"""UI tests for admin-pdf-review.html's save-time row-validity gate (the 2026-12-31 PDF-
extraction regression fix): a flagged row shows a visible "needs review" warning and Save is
blocked for it -- in BOTH PYQ (standard/3col_book) mode and Mock exam mode, since the bug being
fixed here was needs_review/review_reason getting silently thrown away for every non-mock scan
(admin-pdf-review.html used to gate both fields behind `mockMode ? ... : false/null` when reading
a scan result into blocks[]).

Drives the real admin-pdf-review.html entirely offline, same mechanism as
test_admin_pdf_review_hold_for_review_ui.py (a background static file server, every non-127.0.0.1
domain blocked so a Save attempt's fetch() rejects instead of hanging or leaking a real network
call, and the admin "login" gate bypassed via a pre-seeded sessionStorage key).

Run with: python test_admin_pdf_review_needs_review_ui.py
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


_INJECT_BLOCK_JS = """
(b) => {
  blocks.push(Object.assign({
    option_a_diagram_url: null, option_b_diagram_url: null, option_c_diagram_url: null, option_d_diagram_url: null,
    year: null, class_: null, chapter: null, source_tag: null, source_page: null, display_number: null,
    needs_review: false, review_reason: null, crop_image_b64: null, model_read: false,
    question_type: 'mcq', has_diagram: false, diagram_url: null, savePending: false
  }, b));
}
"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 49100
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            def new_page(mock_mode=False):
                ctx = browser.new_context()
                ctx.add_init_script("sessionStorage.setItem('admin_key', 'test-admin-key');")
                pg = ctx.new_page()
                pg.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
                pg.goto(f"http://127.0.0.1:{port}/admin-pdf-review.html", wait_until="domcontentloaded")
                pg.wait_for_function("typeof renderAllBlocks === 'function'", timeout=15000)
                if mock_mode:
                    pg.evaluate("mockMode = true; currentMockName = 'Test Mock'; currentSubject = 'Physics';")
                else:
                    pg.evaluate("currentSubject = 'Physics';")
                pg.evaluate("blocks = []; document.getElementById('summaryBar').style.display = 'flex';")
                return pg

            def save_requests(pg):
                urls = []
                pg.on("request", lambda req: urls.append(req.url) if "pyq-bulk-create" in req.url else None)
                return urls

            # ---- Server-flagged row (needs_review/review_reason), PYQ (non-mock) mode ----
            # This is the exact regression: before the fix, these two fields were read as
            # `mockMode ? ... : false/null`, so a Standard-layout scan's own server-computed flag
            # never reached the DOM at all.
            print("\n# A server-flagged row shows its warning and is flagged in PYQ (non-mock) mode")
            page = new_page(mock_mode=False)
            page.evaluate(_INJECT_BLOCK_JS, {
                "id": "f1", "question": "A clean question with one empty option",
                "option_a": "10 s", "option_b": "20 s", "option_c": "", "option_d": "60 s",
                "correct_answer": "", "needs_review": True,
                "review_reason": "Option(s) C came back empty for an MCQ question -- extraction may have merged or dropped an option.",
            })
            page.evaluate("renderAllBlocks();")
            page.wait_for_selector("#block-f1", state="visible", timeout=10000)
            check("the flagged block has the is-flagged class", "is-flagged" in page.get_attribute("#block-f1", "class"))
            check("the review_reason warning text is visible on the page",
                  "came back empty" in page.text_content("#block-f1"))
            page.close()

            # ---- Save is blocked client-side for an empty-option row, no request ever sent ----
            print("\n# Save is blocked for an empty-option row -- no network request is even attempted")
            page2 = new_page(mock_mode=False)
            page2.evaluate(_INJECT_BLOCK_JS, {
                "id": "f2", "question": "A clean question with one empty option",
                "option_a": "10 s", "option_b": "20 s", "option_c": "", "option_d": "60 s",
                "correct_answer": "",
            })
            page2.evaluate("renderAllBlocks();")
            page2.wait_for_selector("#block-f2", state="visible", timeout=10000)
            urls2 = save_requests(page2)
            page2.click("#save-btn-f2")
            page2.wait_for_timeout(300)
            check("no POST to pyq-bulk-create was sent", len(urls2) == 0, urls2)
            check("a blocking message names the empty option",
                  "empty" in page2.text_content("#dup-warning-f2").lower())
            page2.close()

            # ---- Fixing the empty option unblocks Save (a real request is now attempted) ----
            print("\n# Filling in the missing option unblocks Save")
            page3 = new_page(mock_mode=False)
            page3.evaluate(_INJECT_BLOCK_JS, {
                "id": "f3", "question": "A clean question with one empty option",
                "option_a": "10 s", "option_b": "20 s", "option_c": "", "option_d": "60 s",
                "correct_answer": "",
            })
            page3.evaluate("renderAllBlocks();")
            page3.wait_for_selector("#block-f3", state="visible", timeout=10000)
            page3.fill("#opt-c-f3", "40 s")
            urls3 = save_requests(page3)
            page3.click("#save-btn-f3")
            page3.wait_for_timeout(500)
            check("a POST to pyq-bulk-create was attempted once the option was filled in", len(urls3) >= 1, urls3)
            page3.close()

            # ---- A worked-solution stem is blocked too ----
            print("\n# A worked-solution-looking stem is blocked")
            page4 = new_page(mock_mode=False)
            page4.evaluate(_INJECT_BLOCK_JS, {
                "id": "f4", "question": "Solution: R_P(t) = 2R_0(1/2)^{t/20}, so after 40 s the two samples are equal.",
                "option_a": "10 s", "option_b": "20 s", "option_c": "40 s", "option_d": "60 s",
                "correct_answer": "",
            })
            page4.evaluate("renderAllBlocks();")
            page4.wait_for_selector("#block-f4", state="visible", timeout=10000)
            urls4 = save_requests(page4)
            page4.click("#save-btn-f4")
            page4.wait_for_timeout(300)
            check("no POST was sent for the solution-leak row", len(urls4) == 0, urls4)
            check("the blocking message calls out the worked solution",
                  "worked solution" in page4.text_content("#dup-warning-f4").lower())
            page4.close()

            # ---- An answer pointing to an empty option is cleared, not silently saved ----
            print("\n# An answer pointing at an empty option is cleared on Save")
            page5 = new_page(mock_mode=False)
            page5.evaluate(_INJECT_BLOCK_JS, {
                "id": "f5", "question": "A clean question with one empty option",
                "option_a": "10 s", "option_b": "20 s", "option_c": "", "option_d": "60 s",
                "correct_answer": "c",
            })
            page5.evaluate("renderAllBlocks();")
            page5.wait_for_selector("#block-f5", state="visible", timeout=10000)
            page5.click("#save-btn-f5")
            page5.wait_for_timeout(300)
            check("the answer field was cleared in the DOM", page5.input_value("#ans-f5") == "")
            check("a message explains the answer was cleared",
                  "cleared" in page5.text_content("#dup-warning-f5").lower())
            page5.close()

            # ---- Same wiring also holds in Mock exam mode (must not regress the mock path) ----
            print("\n# The server-flagged-row rendering also still works in Mock exam mode")
            page6 = new_page(mock_mode=True)
            page6.evaluate(_INJECT_BLOCK_JS, {
                "id": "m1", "question": "A mock-exam question with a dropped option",
                "option_a": "A", "option_b": "", "option_c": "C", "option_d": "D",
                "correct_answer": "", "subject": "Physics", "mock_position": 1,
                "needs_review": True, "review_reason": "Option(s) B came back empty for an MCQ question.",
            })
            page6.evaluate("renderAllBlocks();")
            page6.wait_for_selector("#block-m1", state="visible", timeout=10000)
            check("mock-mode flagged block still shows is-flagged", "is-flagged" in page6.get_attribute("#block-m1", "class"))
            check("mock-mode review_reason text still renders", "came back empty" in page6.text_content("#block-m1"))
            page6.close()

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
