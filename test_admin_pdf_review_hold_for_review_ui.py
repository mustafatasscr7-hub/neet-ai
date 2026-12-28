"""UI tests for admin-pdf-review.html's "Review before publishing" tick box (Part 1 of the
admin-upload review gate task).

Drives the real admin-pdf-review.html entirely offline: a background static file server (no
FastAPI/Supabase calls at all), every external domain blocked so page.goto() can't hang waiting
on one (same reasoning as test_ncert_formula_image_ui.py's own docstring). The admin "login" gate
is bypassed by pre-seeding sessionStorage.admin_key via an init script, same mechanism the page's
own returning-session path already uses.

Covers:
1. Ticked by default on a fresh browser (no localStorage key yet).
2. Unticking shows the "go live immediately" confirm; Cancel re-ticks it and changes nothing
   stored; Continue leaves it unticked and persists that.
3. The persisted choice survives a reload.
4. Re-ticking needs no confirm.
5. Hidden entirely in Mock exam mode (a separate review pipeline with nothing to do with it),
   shown again back in PYQ mode.
6. The computed hold_for_review value (what actually reaches the save payload) is correct in
   every one of those states.

Run with: python test_admin_pdf_review_hold_for_review_ui.py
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


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 49000
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            def new_page():
                ctx = browser.new_context()
                ctx.add_init_script("sessionStorage.setItem('admin_key', 'test-admin-key');")
                pg = ctx.new_page()
                pg.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
                pg.goto(f"http://127.0.0.1:{port}/admin-pdf-review.html", wait_until="domcontentloaded")
                pg.wait_for_function("typeof reviewBeforePublishingEnabled === 'function'", timeout=15000)
                # #summaryBar (the tick box's own container) is display:none until a real scan
                # produces blocks to review -- forced visible here since this file tests the tick
                # box's own logic in isolation, not the scan-then-save flow (covered by the
                # offline server tests' own hold_for_review coverage).
                pg.evaluate("document.getElementById('summaryBar').style.display = 'flex';")
                pg.wait_for_selector("#reviewBeforePublishingCheckbox", state="visible", timeout=15000)
                return pg

            print("\n# Ticked by default, nothing in localStorage yet")
            page = new_page()
            check("checkbox starts checked", page.is_checked("#reviewBeforePublishingCheckbox"))
            check("localStorage has no key yet (default, never forced)", page.evaluate("localStorage.getItem('pdf_review_hold_for_review')") is None)
            page.close()

            print("\n# Unticking shows the confirm; Cancel re-ticks it and changes nothing stored")
            page2 = new_page()
            page2.uncheck("#reviewBeforePublishingCheckbox")
            page2.wait_for_selector(".confirm-modal-overlay", state="visible", timeout=5000)
            check("the confirm message warns about going live immediately",
                  "go live to students immediately" in page2.text_content(".confirm-modal-message"))
            page2.click(".confirm-modal-cancel")
            check("Cancel re-ticks the checkbox", page2.is_checked("#reviewBeforePublishingCheckbox"))
            check("Cancel never wrote to localStorage", page2.evaluate("localStorage.getItem('pdf_review_hold_for_review')") is None)
            page2.close()

            print("\n# Unticking, then Continue -- stays unticked, persists")
            page3 = new_page()
            page3.uncheck("#reviewBeforePublishingCheckbox")
            page3.wait_for_selector(".confirm-modal-overlay", state="visible", timeout=5000)
            page3.click(".confirm-modal-ok")
            page3.wait_for_function("!document.getElementById('reviewBeforePublishingCheckbox').checked", timeout=5000)
            check("checkbox stays unticked after Continue", not page3.is_checked("#reviewBeforePublishingCheckbox"))
            check("localStorage now remembers it off", page3.evaluate("localStorage.getItem('pdf_review_hold_for_review')") == "0")

            print("\n# The persisted off-state survives a reload")
            page3.reload(wait_until="domcontentloaded")
            page3.wait_for_function("typeof reviewBeforePublishingEnabled === 'function'", timeout=15000)
            page3.evaluate("document.getElementById('summaryBar').style.display = 'flex';")
            page3.wait_for_selector("#reviewBeforePublishingCheckbox", state="visible", timeout=15000)
            check("checkbox is still unticked after a reload", not page3.is_checked("#reviewBeforePublishingCheckbox"))

            print("\n# Re-ticking needs no confirm")
            page3.check("#reviewBeforePublishingCheckbox")
            check("checkbox is ticked immediately, no modal needed", page3.is_checked("#reviewBeforePublishingCheckbox"))
            check("no confirm modal appeared", page3.locator(".confirm-modal-overlay").count() == 0)
            check("localStorage now remembers it on", page3.evaluate("localStorage.getItem('pdf_review_hold_for_review')") == "1")
            page3.close()

            print("\n# Hidden in Mock exam mode, shown again back in PYQ mode")
            page4 = new_page()
            check("visible in PYQ mode (the default)", page4.is_visible("#reviewGateCheckRow"))
            page4.click("button[data-content-type='mock_exam']")
            check("hidden once Mock exam mode is selected", not page4.is_visible("#reviewGateCheckRow"))
            page4.click("button[data-content-type='pyq']")
            # selectContentType also resets #summaryBar itself to display:none (a real content-
            # type switch clears the current scan) -- re-forced visible here for the same reason
            # as new_page()'s own override, to check reviewGateCheckRow's OWN display in
            # isolation from that unrelated reset.
            page4.evaluate("document.getElementById('summaryBar').style.display = 'flex';")
            check("visible again back in PYQ mode", page4.is_visible("#reviewGateCheckRow"))
            page4.close()

            print("\n# The computed hold_for_review value (what the save payload actually sends) is correct in every state")
            page5 = new_page()
            check("PYQ mode, ticked (default) -> hold_for_review computes true",
                  page5.evaluate("!mockMode && reviewBeforePublishingEnabled()") is True)
            page5.uncheck("#reviewBeforePublishingCheckbox")
            page5.wait_for_selector(".confirm-modal-overlay", state="visible", timeout=5000)
            page5.click(".confirm-modal-ok")
            page5.wait_for_function("!document.getElementById('reviewBeforePublishingCheckbox').checked", timeout=5000)
            check("PYQ mode, unticked -> hold_for_review computes false",
                  page5.evaluate("!mockMode && reviewBeforePublishingEnabled()") is False)
            page5.check("#reviewBeforePublishingCheckbox")
            page5.click("button[data-content-type='mock_exam']")
            check("Mock exam mode, even with the box re-ticked -> hold_for_review computes false (mock rows are never review-gated by this box)",
                  page5.evaluate("!mockMode && reviewBeforePublishingEnabled()") is False)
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
