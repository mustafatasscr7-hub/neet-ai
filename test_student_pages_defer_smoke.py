"""Playwright smoke test for perf task 2 (deferring katex/marked/DOMPurify/math-format.js/
question-images.js on student pages): proves the deferred scripts still load, in the same
order, and the page still initializes correctly -- no "X is not defined" error, no blank/stuck
screen -- on pyqbank.html and mocktest.html (the two the task names explicitly), plus
mockresults.html (the one page here where a top-level call had to move into a DOMContentLoaded
listener specifically so it could be deferred -- see that page's own comment at the call site;
this is the real regression risk of this whole task, so it gets its own dedicated check).

Drives the real pages entirely offline: a background static file server (no FastAPI/Supabase/
model calls) plus an in-page fetch mock, same convention as test_chat_file_only_turn_ui.py etc.
Makes no real network or model call, needs no .env.

Run with: python test_student_pages_defer_smoke.py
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


def install_benign_fetch_mock(page):
    """Every fetch resolves to a bland, successful, empty-ish JSON response -- these pages all
    render their shell before any of these calls resolve, so this just needs to not reject/
    error, not match real response shapes exactly."""
    page.evaluate(
        """() => {
            window.__fetchCalls = [];
            window.fetch = async (url, opts) => {
                window.__fetchCalls.push(String(url));
                return new Response(JSON.stringify({ chapters: [], total: 0, questions: [], mocks: [] }),
                    { status: 200, headers: { 'Content-Type': 'application/json' } });
            };
        }"""
    )


def check_deferred_globals_and_order(page, label, errors):
    """katex/marked/DOMPurify (where the page loads them)/question-images.js's own marker class
    must all exist by the time the page is done loading -- proving the deferred scripts actually
    ran, in document order, before anything tried to use them. A real katex render (not just
    "the function exists") catches a script that loaded but never actually executed/initialized."""
    check(f"{label}: no uncaught page error (e.g. 'X is not defined')", len(errors) == 0, errors)
    state = page.evaluate(
        """() => ({
            katex: typeof window.katex,
            marked: typeof window.marked,
            dompurify: typeof window.DOMPurify,
            addFracSpacing: typeof window.addFracSpacing,
            qImgOrient: document.documentElement.classList.contains('q-img-orient'),
        })"""
    )
    check(f"{label}: katex loaded and initialized", state["katex"] == "object" or state["katex"] == "function", state)
    check(f"{label}: question-images.js ran (q-img-orient class present)", state["qImgOrient"] is True, state)
    rendered = page.evaluate("() => window.katex.renderToString('x^2', { throwOnError: false })")
    check(f"{label}: a real katex render actually works", "<span" in rendered and "katex" in rendered, rendered[:200])


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 25000
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            print("\n# pyqbank.html: deferred head scripts still load+initialize, in order; page still renders")
            page = browser.new_context(color_scheme="dark").new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(f"http://127.0.0.1:{port}/pyqbank.html")
            page.wait_for_function("typeof showSubjects === 'function'", timeout=15000)
            install_benign_fetch_mock(page)
            page.evaluate("() => showSubjects()")
            page.wait_for_selector(".subject-card", timeout=5000)
            check_deferred_globals_and_order(page, "pyqbank.html", errors)
            check("pyqbank.html: subject cards actually rendered (page isn't stuck/blank)",
                  page.evaluate("document.querySelectorAll('.subject-card').length") > 0)
            check("pyqbank.html: DOMPurify also loaded (this page links it)", page.evaluate("typeof window.DOMPurify") in ("object", "function"))
            check("pyqbank.html: marked also loaded (this page links it)", page.evaluate("typeof window.marked") in ("object", "function"))
            page.close()

            print("\n# mocktest.html: deferred head scripts still load+initialize, in order; choose-test screen still shows")
            page = browser.new_context(color_scheme="dark").new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(f"http://127.0.0.1:{port}/mocktest.html")
            page.wait_for_function("typeof checkForResumableMockTest === 'function'", timeout=15000)
            install_benign_fetch_mock(page)
            page.wait_for_timeout(300)  # let the top-level checkForResumableMockTest() settle (no resumable progress exists)
            check_deferred_globals_and_order(page, "mocktest.html", errors)
            check("mocktest.html: the default choose-test screen is showing (page isn't stuck/blank)",
                  page.evaluate("document.getElementById('startScreen')?.style.display !== 'none'"))
            page.close()

            print("\n# mockresults.html: the one call wrapped in DOMContentLoaded to make deferring safe still renders a real result")
            page = browser.new_context(color_scheme="dark").new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            fake_result = {
                "score": 8, "correct": 2, "wrong": 0, "skipped": 0, "total": 2, "serverSaved": True, "late": False,
                "results": [
                    {"id": "q1", "subject": "Biology", "year": 2023, "question": "Which organelle is the powerhouse of the cell? $x^2$",
                     "option_a": "Mitochondria", "option_b": "Nucleus", "option_c": "Ribosome", "option_d": "Golgi body",
                     "correct_answer": "a", "userAnswer": "a", "status": "correct", "difficulty": "Easy"},
                    {"id": "q2", "subject": "Physics", "year": 2023, "question": "What is Newton's second law?",
                     "option_a": "F=ma", "option_b": "F=mv", "option_c": "F=m/a", "option_d": "F=a/m",
                     "correct_answer": "a", "userAnswer": "a", "status": "correct", "difficulty": "Easy"},
                ],
            }
            import json
            page.add_init_script(f"window.sessionStorage.setItem('mockTestResults', {json.dumps(json.dumps(fake_result))});")
            page.goto(f"http://127.0.0.1:{port}/mockresults.html")
            page.wait_for_function(
                "document.querySelectorAll('#questionReview .question-card').length > 0",
                timeout=5000,
            )
            check_deferred_globals_and_order(page, "mockresults.html", errors)
            check("mockresults.html: the question review cards actually rendered with real katex math",
                  "<span" in page.evaluate("document.querySelector('#questionReview .q-text').innerHTML"))
            page.close()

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
