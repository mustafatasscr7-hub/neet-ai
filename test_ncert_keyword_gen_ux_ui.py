"""Browser regression test for the "Generate keywords" UX added around admin-ncert-content.html's
manual chapter save (and Apply): an inline "Generate keywords" prompt with a pending-section count
and estimated cost shown right where the save success message appears, plus a "Generate keywords
after saving" checkbox that runs that same generation automatically. Covers exactly the two things
that are only observable in the real DOM (everything else -- caps, partial failures, the
all-pending endpoint -- is covered by test_ncert_all_pending_keywords.py /
test_ncert_keywords_generation.py against the plain FastAPI TestClient):

1. After a manual "Save all", the inline "Generate keywords" button appears with the right
   pending-section count.
2. With "Generate keywords after saving" checked, a later save fires exactly one automatic
   /admin/ncert-content/keywords request -- no manual click, and not fired twice.

Runs the real server.py app under uvicorn with its lifespan swapped for a fake one (see
playwright_server_lifespan_patch_gotcha in memory) so Supabase/DeepSeek are in-memory fakes --
no real credentials, no real spend, nothing printed/committed from NCERT text (this test's own
section text is a short placeholder, never real NCERT content).

Needs the `playwright` package with its chromium browser installed (pip install playwright &&
playwright install chromium) -- prints SKIPPED and exits 0 if missing, so this never breaks a run
in an environment without it.

Run with: python test_ncert_keyword_gen_ux_ui.py
"""
import asyncio
import contextlib
import io
import os
import sys
import threading
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


def init_manual_chapter(page, cls, subject, name, sections):
    """Seeds the manual editor's in-memory section list directly via the page's own
    initManualChapter(), instead of driving "Add section"/typing through the DOM. Per the
    ncert-manual-chapter-entry memory, real .fill()/.click() inside this page's dynamically
    rebuilt editable-section-row subtree is unreliable in headless Chrome here, even when the
    element is confirmed present/visible -- and what's under test here is the save/auto-generate
    flow, not section typing, so calling the same real (non-test-only) JS function the "New
    chapter" panel itself calls on load is the direct, equally-real way to get there."""
    page.evaluate(
        "([sections, cls, subject, name]) => initManualChapter(sections, cls, subject, name)",
        [sections, cls, subject, name],
    )


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    import server
    import test_admin_ncert_content as base  # FakeAsyncClient/FakeDeepSeekClient, no real Supabase/DeepSeek

    import uvicorn
    from fastapi.responses import HTMLResponse

    ADMIN_KEY = base.ADMIN_KEY

    @contextlib.asynccontextmanager
    async def fake_lifespan(app):
        server.ADMIN_PASSWORD = ADMIN_KEY
        server.CONTRACTOR_PDF_KEY = base.CONTRACTOR_KEY
        server._admin_login_attempts.clear()
        server._rate_buckets.clear()
        server._rate_windows.clear()
        server._ncert_content_previews.clear()
        server._is_deepseek_peak_hour = lambda: True
        server.async_client = base.FakeAsyncClient()
        server.deepseek_client = base.FakeDeepSeekClient()
        yield

    server.app.router.lifespan_context = fake_lifespan

    port = 8000 + (os.getpid() % 1000) + 18000
    base_url = f"http://127.0.0.1:{port}"

    @server.app.get("/admin-ncert-content.html")
    def _serve_admin_page():
        with open(os.path.join(HERE, "admin-ncert-content.html"), "r", encoding="utf-8") as f:
            text = f.read()
        return HTMLResponse(text.replace(
            "const API_BASE = 'https://neet-ai-production.up.railway.app';",
            f"const API_BASE = '{base_url}';",
        ))

    config = uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="warning")
    uv_server = uvicorn.Server(config)

    def _run_server():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(uv_server.serve())

    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if uv_server.started:
                break
            time.sleep(0.1)
        check("local test server started", uv_server.started)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            page.add_init_script(f"sessionStorage.setItem('admin_key', {ADMIN_KEY!r});")
            page.goto(f"{base_url}/admin-ncert-content.html")
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            page.wait_for_selector("#manualSections .edit-section-row", timeout=15000)

            three_sections = [
                {"heading": "1.1 Intro", "text": base.CLEAN_PARA},
                {"heading": "1.2 Body", "text": base.CLEAN_PARA},
                {"heading": "1.3 Summary", "text": base.CLEAN_PARA},
            ]

            # ---- 1. inline "Generate keywords" button appears after a manual Save all ----
            init_manual_chapter(page, "11", "Biology", "ZZ UX Test Chapter One", three_sections)
            page.evaluate("() => saveManualChapter()")
            page.wait_for_selector("#manualSections-saveall-status.success", timeout=15000)

            kw_button = page.wait_for_selector("#manualSections-kwgen button", timeout=10000)
            check("inline 'Generate keywords' button appears after Save all", kw_button is not None)
            check("button says 'Generate keywords'", kw_button.inner_text().strip() == "Generate keywords", kw_button.inner_text())
            prompt_text = page.inner_text("#manualSections-kwgen")
            check("prompt shows the right pending-section count (3)", "3" in prompt_text and "pending keywords" in prompt_text, prompt_text)

            # ---- clicking it runs the real pending-only generation and shows a result ----
            kw_button.click()
            page.wait_for_function(
                "document.querySelector('#manualSections-kwgen .kw-progress-line') && "
                "document.querySelector('#manualSections-kwgen .kw-progress-line').textContent.includes('Generated keywords')",
                timeout=10000,
            )
            result_text = page.inner_text("#manualSections-kwgen")
            check("clicking it reports 3 of 3 sections generated", "Generated keywords for 3 of 3 section" in result_text, result_text)

            # ---- 2. "Generate keywords after saving" fires the same request automatically, once ----
            page.check("#manualAutoGenKeywordsCheckbox")
            check("checking it also checks the upload panel's checkbox (shared pref)",
                  page.is_checked("#uploadAutoGenKeywordsCheckbox"))

            requests_seen = []
            page.on("request", lambda req: requests_seen.append(req.url) if req.method == "POST" else None)

            init_manual_chapter(page, "11", "Biology", "ZZ UX Test Chapter Two", three_sections)
            page.evaluate("() => saveManualChapter()")
            page.wait_for_selector("#manualSections-saveall-status.success", timeout=15000)
            page.wait_for_function(
                "document.querySelector('#manualSections-kwgen .kw-progress-line') && "
                "document.querySelector('#manualSections-kwgen .kw-progress-line').textContent.includes('Generated keywords')",
                timeout=10000,
            )

            kw_calls = [u for u in requests_seen if u.endswith("/admin/ncert-content/keywords")]
            check("exactly one automatic /admin/ncert-content/keywords call fired", len(kw_calls) == 1, kw_calls)
            auto_result_text = page.inner_text("#manualSections-kwgen")
            check("auto-run reports success with no manual click needed", "Generated keywords for 3 of 3 section" in auto_result_text, auto_result_text)
            check("no leftover 'Generate keywords' button after a successful auto-run",
                  page.query_selector("#manualSections-kwgen button") is None)

            browser.close()
    finally:
        uv_server.should_exit = True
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
