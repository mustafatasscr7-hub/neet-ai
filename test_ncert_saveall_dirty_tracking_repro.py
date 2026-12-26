"""Reproduction (and, once fixed, regression) test for the reported bug: "in
admin-ncert-content.html, the Save all button does not save the chapter" -- for the
loaded-chapter section editor (#detailSections), not the manual/preview editors.

Drives every way admin-ncert-content.html's own section box can be edited -- typing (including
right at the edge of a figure marker, a struct block, a "_{}"/"^{}" marker, and a nested
fraction), the Formula keyboard's "Format formula" button, the fraction pop-up, formula-from-image
Insert (fake Gemini provider, real paste-with-image event), "Save as figure" (fake Storage write,
real drop-with-image event), and a plain-text paste -- and checks, for each: did the section
actually get marked dirty (Save all's own count), and does clicking Save all then send exactly one
real request and leave the chapter saved. A plain-text DROP (no custom code at all in this file --
see fkDropSection's own comment, it deliberately falls through to the browser's native drop
handling) is exercised too, but only to confirm the handler itself never throws; the browser's
native insert-on-drop action never fires for a script-dispatched (untrusted) DragEvent, so that
path cannot be end-to-end verified from an automated test and is not scored as pass/fail here.

Synthetic strings only throughout -- never real NCERT text (CLEAN_PARA, reused from
test_admin_ncert_content.py, is a made-up placeholder sentence).

Fully offline: Supabase and Gemini are in-memory fakes (StorageFakeAsyncClient below extends
test_admin_ncert_content.FakeAsyncClient with the one Storage upload/sign route "Save as figure"
needs; the Gemini fake is test_ncert_formula_from_image.FakeGeminiClient, same as that file's own
tests). No real network, no real spend, nothing printed/committed beyond lengths.

Needs the `playwright` package with its chromium browser installed (pip install playwright &&
playwright install chromium) -- prints SKIPPED and exits 0 if missing.

Run with: python test_ncert_saveall_dirty_tracking_repro.py
"""
import asyncio
import base64
import contextlib
import io
import os
import sys
import threading
import time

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


def tiny_png_b64():
    from PIL import Image
    img = Image.new("RGB", (24, 24), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    import server
    import test_admin_ncert_content as base  # FakeAsyncClient/FakeResp/CLEAN_PARA
    import test_ncert_formula_from_image as imgbase  # FakeGeminiClient/FakeGeminiResponse

    import uvicorn
    from fastapi.responses import HTMLResponse, Response

    ADMIN_KEY = base.ADMIN_KEY
    CLEAN_PARA = base.CLEAN_PARA
    CLS, SUBJECT, CHAPTER = "11", "Biology", "ZZ Save All Repro Chapter"

    class StorageFakeAsyncClient(base.FakeAsyncClient):
        """Adds the one Supabase Storage route "Save as figure" needs
        (/admin/ncert-figure-upload -> _store_chat_upload) on top of the shared ncert_* fakes --
        everything else is unchanged."""

        async def post(self, url, headers=None, params=None, json=None, **kw):
            if "/storage/v1/object/sign/" in url:
                paths = (json or {}).get("paths", [])
                return base.FakeResp(200, [{"path": p, "signedURL": f"/fake/{p}"} for p in paths])
            if "/storage/v1/object/" in url:
                self.calls.append(("POST", url, params, json))
                return base.FakeResp(200, {}, text="")
            return await super().post(url, headers=headers, params=params, json=json, **kw)

    @contextlib.asynccontextmanager
    async def fake_lifespan(app):
        server.ADMIN_PASSWORD = ADMIN_KEY
        server.CONTRACTOR_PDF_KEY = base.CONTRACTOR_KEY
        server._admin_login_attempts.clear()
        server._rate_buckets.clear()
        server._rate_windows.clear()
        server._ncert_content_previews.clear()
        server._ncert_sections_cache["by_id"] = {}
        server._ncert_sections_cache["index_lines"] = []
        server._ncert_sections_cache["loaded_at"] = 0.0
        server._NCERT_FORMULA_KNOWN_BAD_MODELS.clear()
        server._NCERT_FORMULA_CONFIRMED_WORKING_MODELS.clear()
        server._NCERT_FORMULA_AVAILABLE_MODELS_CACHE["ids"] = None
        server._NCERT_FORMULA_AVAILABLE_MODELS_CACHE["fetched_at"] = 0.0
        server._NCERT_FORMULA_SENTRY_LAST_SENT.clear()

        fake = StorageFakeAsyncClient()
        # Section 1 (ordinal 1) starts with an unformatted "H2O" on purpose -- used by scenario 2
        # below to isolate Format formula's own dirty-marking from typing's own (CLEAN_PARA alone
        # has nothing for Format formula to change).
        texts = {1: CLEAN_PARA + " The molecule H2O is common."}
        for i, heading in enumerate([
            "9.1 One", "9.2 Two", "9.3 Three", "9.4 Four", "9.5 Five", "9.6 Six", "9.7 Seven",
        ]):
            text = texts.get(i, CLEAN_PARA)
            fake.table.insert({
                "class": CLS, "subject": SUBJECT, "chapter": CHAPTER, "heading": heading,
                "ordinal": i, "text": text, "word_count": len(text.split()), "keywords": None,
            })
        server.async_client = fake
        server.gemini_client = imgbase.FakeGeminiClient(response=imgbase.FakeGeminiResponse("H_{2}O"))
        app.state.fake = fake
        yield

    server.app.router.lifespan_context = fake_lifespan

    port = 8000 + (os.getpid() % 1000) + 19000
    base_url = f"http://127.0.0.1:{port}"

    @server.app.get("/admin-ncert-content.html")
    def _serve_admin_page():
        with open(os.path.join(HERE, "admin-ncert-content.html"), "r", encoding="utf-8") as f:
            text = f.read()
        return HTMLResponse(text.replace(
            "const API_BASE = 'https://neet-ai-production.up.railway.app';",
            f"const API_BASE = '{base_url}';",
        ))

    # The real app serves these as static files (Vercel, alongside the HTML) -- server.py itself
    # has no static-file route at all. admin-ncert-content.html loads both via a relative
    # "./..." <script src>, so without these two routes FormulaFormat is left undefined, which
    # throws partway through the page's own top-level script and silently aborts it before it
    # ever reaches the enterDashboard() call at the bottom -- #dashboard then never appears, which
    # looks like (and was previously misdiagnosed as) a Playwright/sandbox rendering issue.
    for _js_name in ("formula-format.js", "confirm-modal.js"):
        def _make_js_route(name):
            def _serve_js():
                with open(os.path.join(HERE, name), "r", encoding="utf-8") as f:
                    return Response(f.read(), media_type="application/javascript")
            return _serve_js
        server.app.get(f"/{_js_name}")(_make_js_route(_js_name))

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

        png_b64 = tiny_png_b64()

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            page_errors = []
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.add_init_script(f"sessionStorage.setItem('admin_key', {ADMIN_KEY!r});")
            page.goto(f"{base_url}/admin-ncert-content.html")
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)

            page.evaluate(
                "([cls, subject, chapter]) => openChapterDetail(encodeURIComponent(cls), encodeURIComponent(subject), encodeURIComponent(chapter))",
                [CLS, SUBJECT, CHAPTER],
            )
            page.wait_for_selector("#detailSections .edit-section-row", timeout=15000)

            def dirty_ordinals():
                return page.evaluate(
                    "() => window._editState.detailSections.sections.map((s,i)=>s._dirty?i:null).filter(i=>i!==null)"
                )

            def section_text(i):
                return page.evaluate(f"() => window._editState.detailSections.sections[{i}].text")

            def open_section(i):
                # Only one section's editor exists in the DOM at a time (renderEditableSectionsList
                # fully rebuilds #detailSections' innerHTML on every open/close -- see
                # toggleSectionEditor) -- same real function a click on the row head calls. Per the
                # ncert-manual-chapter-entry memory, a real .click() into this dynamically rebuilt
                # subtree is unreliable in headless Chrome here, so this drives it the same direct
                # way that existing suite already does for this page.
                page.evaluate(f"() => toggleSectionEditor('detailSections', {i})")
                page.wait_for_selector(f"#detailSections-text-{i}", timeout=10000)

            check("no section starts dirty", dirty_ordinals() == [], dirty_ordinals())
            check(
                "Save all starts disabled at (0)",
                page.inner_text("#detailSections-saveall-top") == "Save all (0)"
                and page.is_disabled("#detailSections-saveall-top"),
                page.inner_text("#detailSections-saveall-top"),
            )

            # ---- 1. Typing: smart typing right at the edge of a figure marker, a struct block, a
            # "_{}"/"^{}" marker, and a nested fraction (each ends with the space that triggers
            # Smart typing's own transform) ----
            open_section(0)
            page.click("#detailSections-text-0")
            page.keyboard.press("Control+End")
            page.keyboard.type("\n[[figure: ncert-figures/fake.png | A labelled diagram]] ")
            page.keyboard.type("\n[[struct]]\nA  -  B\n[[/struct]] ")
            page.keyboard.type("H_{2}O and E^{2} ")
            page.keyboard.type("value is (e / (e / m_{e})) ")
            check("typing marks the section dirty (fkSmartTypingOnInput never silently breaks onFieldEdited)",
                  0 in dirty_ordinals(), dirty_ordinals())
            check("no uncaught JS exception while typing past a figure marker/struct block/marker/nested fraction",
                  page_errors == [], page_errors)

            # ---- 2. Formula keyboard: "Format formula" button ----
            # Section 1 was seeded with an unformatted "H2O" (see the chapter seed above) --
            # CLEAN_PARA alone has nothing for Format formula to change, and fkFormatSelection is a
            # deliberate no-op (never even calls fkInsertAtCaret) when result.count is 0, which on
            # its own correctly leaves a section clean; this isolates Format formula's own dirty-
            # marking from typing's (already covered by scenario 1 above).
            open_section(1)
            page.click("#detailSections-text-1")
            page.keyboard.press("Control+A")
            page.click("#fk-btn-detailSections-text-1")  # open the panel first -- it starts closed
            # Scoped to #detailSections -- the hidden "New chapter" manual editor's own first
            # section row (always present in the DOM alongside the loaded-chapter editor) has an
            # identically-labelled button, which an unscoped text selector would also match.
            page.click("#detailSections button:has-text('Format formula')")
            check("Formula keyboard's Format formula marks the section dirty", 1 in dirty_ordinals(), dirty_ordinals())

            # ---- 3. Fraction pop-up ----
            open_section(2)
            page.click("#detailSections-text-2")
            page.keyboard.press("Control+End")
            page.click("#detailSections button:has-text('a/b')")
            page.fill("#fkFracNumInput", "a")
            page.fill("#fkFracDenInput", "b")
            page.keyboard.press("Enter")
            check("Fraction pop-up confirm marks the section dirty", 2 in dirty_ordinals(), dirty_ordinals())
            check("fraction pop-up inserted text landed in the section", "(a / b)" in (section_text(2) or ""), section_text(2))

            # ---- 4. Formula-from-image Insert, via a real paste event carrying an image (fake Gemini) ----
            open_section(3)
            page.evaluate(
                """([sel, b64]) => {
                    const el = document.querySelector(sel);
                    el.focus();
                    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
                    const file = new File([bytes], 'formula.png', { type: 'image/png' });
                    const dt = new DataTransfer();
                    dt.items.add(file);
                    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
                }""",
                ["#detailSections-text-3", png_b64],
            )
            page.wait_for_selector("#fkImgInsertBtn:not([disabled])", timeout=10000)
            page.click("#fkImgInsertBtn")
            check("Formula-from-image Insert marks the section dirty", 3 in dirty_ordinals(), dirty_ordinals())
            check("the model's transcription landed in the section", "H" in (section_text(3) or ""), section_text(3))

            # ---- 5. Save as figure, via a real drop event carrying an image (fake Storage) ----
            open_section(4)
            page.evaluate(
                """([sel, b64]) => {
                    const el = document.querySelector(sel);
                    el.focus();
                    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
                    const file = new File([bytes], 'diagram.png', { type: 'image/png' });
                    const dt = new DataTransfer();
                    dt.items.add(file);
                    el.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true }));
                }""",
                ["#detailSections-text-4", png_b64],
            )
            page.wait_for_selector("#fkImgSaveFigureBtn:not([disabled])", timeout=10000)
            page.click("#fkImgSaveFigureBtn")
            page.fill("#fkImgFigureCaption", "Test diagram caption")
            page.click("#fkImgSaveFigureConfirmBtn")
            page.wait_for_function(
                "() => window._editState.detailSections.sections[4]._dirty === true", timeout=10000,
            )
            check("Save as figure marks the section dirty", 4 in dirty_ordinals(), dirty_ordinals())
            check("a [[figure: ...]] marker landed in the section", "[[figure:" in (section_text(4) or ""), section_text(4))

            # ---- 6. Plain-text paste (fkPaste's own custom, non-image branch) ----
            open_section(5)
            page.evaluate(
                """(sel) => {
                    const el = document.querySelector(sel);
                    el.focus();
                    const dt = new DataTransfer();
                    dt.setData('text/plain', 'pasted plain text addition');
                    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
                }""",
                "#detailSections-text-5",
            )
            check("plain-text paste marks the section dirty", 5 in dirty_ordinals(), dirty_ordinals())
            check("the pasted text landed in the section", "pasted plain text addition" in (section_text(5) or ""), section_text(5))

            # ---- 7. Plain-text drop: no custom code in this file handles it at all (see
            # fkDropSection's own comment) -- only checked for "does not throw", never scored as a
            # dirty-tracking pass/fail, since a script-dispatched DragEvent is untrusted and
            # Chromium never runs its native drop-insert default action for one. ----
            open_section(6)
            page.evaluate(
                """(sel) => {
                    const el = document.querySelector(sel);
                    el.focus();
                    const dt = new DataTransfer();
                    dt.setData('text/plain', 'dropped plain text, never actually inserted here');
                    el.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true }));
                }""",
                "#detailSections-text-6",
            )
            check("no uncaught JS exception from a plain-text drop (fkDropSection's early return)", page_errors == [], page_errors)

            # ---- Save all: exactly one request, all 6 actually-dirty sections saved ----
            requests_seen = []
            page.on("request", lambda req: requests_seen.append(req.url) if req.method == "POST" else None)
            dirty_before = dirty_ordinals()
            check("6 sections are dirty going into Save all (0-5; the text drop in 6 never applies)",
                  dirty_before == [0, 1, 2, 3, 4, 5], dirty_before)

            page.click("#detailSections-saveall-top")
            page.wait_for_selector("#detailSections-saveall-status.success, #detailSections-saveall-status.error", timeout=10000)

            saveall_calls = [u for u in requests_seen if u.endswith("/admin/ncert-content/chapter/save-all")]
            check("clicking Save all sends exactly one save-all request", len(saveall_calls) == 1, saveall_calls)
            status_text = page.inner_text("#detailSections-saveall-status")
            check("Save all reports success", status_text == "All changes saved.", status_text)
            check("every dirty section is cleared after a successful Save all", dirty_ordinals() == [], dirty_ordinals())
            check("no uncaught JS exception anywhere in this test", page_errors == [], page_errors)

            fake = server.app.state.fake
            saved_rows = fake.table.get({"class": f"eq.{CLS}", "subject": f"eq.{SUBJECT}", "chapter": f"eq.{CHAPTER}", "order": "ordinal"})
            check("the chapter actually has 7 rows after Save all (nothing lost/duplicated)", len(saved_rows) == 7, len(saved_rows))
            check("section 0's typed additions are actually in the saved row",
                  "[[figure:" in saved_rows[0]["text"] and "[[struct]]" in saved_rows[0]["text"] and "H_{2}O" in saved_rows[0]["text"],
                  saved_rows[0]["text"])

            # ---- The actual root cause found while reproducing: /chapter/save-all never gates on
            # validate_sections flags (confirmed above and by test_ncert_save_all.py's own
            # test_structural_flags_computed_once_over_whole_batch) -- it always writes, flags or
            # not. But renderFlagsBox's old, shared wording ("Structural validation failed --
            # Apply/Save is disabled until this is fixed") was reused verbatim for #detailFlagsBox,
            # which is wrong there: nothing was ever disabled, and the save right above it just
            # succeeded. An admin who clicked Save all, had it succeed, and was told in the very
            # next breath that "Save is disabled until this is fixed" could easily conclude -- with
            # zero actual errors anywhere to contradict them -- that the chapter was never saved at
            # all. This is the fix: section 2's heading is retyped to duplicate section 0's own
            # (unchanged since scenario 1 -- "9.1 One") -- a real, raised flag -- and Save all is
            # clicked again, through the same real typing + click path every other scenario uses. ----
            open_section(2)
            page.click("#detailSections-heading-2")
            page.keyboard.press("Control+A")
            page.keyboard.type("9.1 One")
            check("retyping the heading marks section 2 dirty again", 2 in dirty_ordinals(), dirty_ordinals())
            page.click("#detailSections-saveall-top")
            page.wait_for_selector("#detailSections-saveall-status.success, #detailSections-saveall-status.error", timeout=10000)

            check("Save all with a raised flag still reports success (never actually blocked)",
                  page.inner_text("#detailSections-saveall-status") == "All changes saved.",
                  page.inner_text("#detailSections-saveall-status"))
            flags_box_text = page.inner_text("#detailFlagsBox")
            check("the flags box shows the actual duplicate-heading flag", "duplicate" in flags_box_text.lower(), flags_box_text)
            check("the flags box no longer claims Save is disabled (the actual bug)",
                  "disabled" not in flags_box_text.lower(), flags_box_text)
            check("the flags box instead says it was saved anyway", "saved" in flags_box_text.lower(), flags_box_text)
            rows_after_dup = fake.table.get({"class": f"eq.{CLS}", "subject": f"eq.{SUBJECT}", "chapter": f"eq.{CHAPTER}", "order": "ordinal"})
            check("the duplicate-heading edit was actually written, flag or not",
                  rows_after_dup[2]["heading"] == rows_after_dup[0]["heading"], rows_after_dup[2]["heading"])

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
    sys.stdout.reconfigure(encoding="utf-8")
    ok = main()
    sys.exit(0 if ok else 1)
