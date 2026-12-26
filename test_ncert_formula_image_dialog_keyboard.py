"""UI tests for the "Formula from image" dialog's two newest features (Part B of the task):

1. A "Keyboard" button that opens the SAME Formula keyboard (Sub/Sup, arrows, symbols, common
   formulas) as a floating pop-up ABOVE the dialog, bound to the dialog's own Text box, without
   pushing the Text/Preview columns' own layout -- closing on outside click, Esc (without closing
   the whole dialog underneath it) or its own close button, with the Text box staying freely
   editable throughout.
2. A "Re-read" button that re-runs the same pasted image through the endpoint again, with a
   loading state, replacing Text/Preview only once the new result arrives -- and leaving the
   current text completely untouched if the re-read fails.

Drives the real admin-ncert-content.html entirely offline, same harness as
test_ncert_formula_image_ui.py (a background static file server, every external domain blocked,
/admin/ncert-formula-from-image mocked via window.fetch) -- duplicated here rather than imported,
matching this codebase's existing one-file-per-feature UI test convention.

Run with: python test_ncert_formula_image_dialog_keyboard.py
"""
import base64
import http.server
import io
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


def make_png_data_url(size=(60, 30)):
    from PIL import Image
    img = Image.new("RGB", size, (200, 200, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def serve(directory, port):
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=directory, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


INJECT_TEST_TEXTAREA = """() => {
    const ta = document.createElement('textarea');
    ta.id = 'fkTestSection';
    ta.setAttribute('onpaste', "fkPaste('fkTestSection', event)");
    ta.setAttribute('ondragover', "fkDragOverSection(event)");
    ta.setAttribute('ondrop', "fkDropSection('fkTestSection', event)");
    document.body.appendChild(ta);
}"""

# Each call's own response comes from `responses`, one per call in order -- lets a test give the
# initial automatic read and a later Re-read genuinely different results.
MOCK_FORMULA_ENDPOINT_SEQUENCE = """(responses) => {
    window.__formulaCalls = [];
    let idx = 0;
    const origFetch = window.fetch;
    window.fetch = async (url, opts) => {
        const u = String(url);
        if (u.endsWith('/admin/ncert-formula-from-image')) {
            window.__formulaCalls.push(JSON.parse(opts.body));
            const spec = responses[Math.min(idx, responses.length - 1)];
            idx++;
            return new Response(JSON.stringify(spec.body), { status: spec.status || 200, headers: { 'Content-Type': 'application/json' } });
        }
        return origFetch ? origFetch(url, opts) : new Response('{}', { status: 200 });
    };
}"""

DISPATCH_IMAGE_PASTE = """async (dataUrl) => {
    const blob = await (await fetch(dataUrl)).blob();
    const file = new File([blob], 'formula.png', { type: 'image/png' });
    const dt = new DataTransfer();
    dt.items.add(file);
    const ev = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
    document.getElementById('fkTestSection').dispatchEvent(ev);
}"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 48000
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            def new_page():
                ctx = browser.new_context()
                pg = ctx.new_page()
                pg.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
                pg.goto(f"http://127.0.0.1:{port}/admin-ncert-content.html", wait_until="domcontentloaded")
                pg.wait_for_function("typeof renderPreviewBlocksHtml === 'function'", timeout=15000)
                return pg

            def open_dialog_with_first_result(body, status=200):
                pg = new_page()
                pg.evaluate(INJECT_TEST_TEXTAREA)
                pg.evaluate(MOCK_FORMULA_ENDPOINT_SEQUENCE, [{"status": status, "body": body}])
                pg.evaluate(DISPATCH_IMAGE_PASTE, make_png_data_url())
                pg.wait_for_function("!!document.getElementById('fkImgOverlay').classList.contains('open')", timeout=5000)
                pg.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
                return pg

            # ---------------- Keyboard pop-up ----------------
            print("\n# Keyboard pop-up: opens with Sub/Sup/arrows/symbols, bound to the dialog's own Text box")
            page = open_dialog_with_first_result({"text": "x = (a / b)", "uncertain": []})
            check("the pop-up starts closed", not page.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            page.click("#fkImgKbBtn")
            check("clicking Keyboard opens the pop-up", page.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            body_html = page.evaluate("document.getElementById('fkImgKbPopupBody').innerHTML")
            check("the pop-up's own body contains a Sub button", "fkToggleSub" in body_html, body_html[:200])
            check("the pop-up's own body contains a Sup button", "fkToggleSup" in body_html, body_html[:200])
            check("the pop-up's own body contains the arrows row", "Arrows" in body_html)
            check("the pop-up's own body contains the common formulas row", "Common formulas" in body_html)
            page.close()

            print("\n# Keyboard pop-up: stacks above the dialog (z-index) and never pushes the Text/Preview layout")
            page2 = open_dialog_with_first_result({"text": "x = (a / b)", "uncertain": []})
            rect_before = page2.evaluate("document.getElementById('fkImgTextInput').getBoundingClientRect().width")
            overlay_z = int(page2.evaluate("getComputedStyle(document.getElementById('fkImgOverlay')).zIndex"))
            page2.click("#fkImgKbBtn")
            popup_z = int(page2.evaluate("getComputedStyle(document.getElementById('fkImgKbPopup')).zIndex"))
            rect_after = page2.evaluate("document.getElementById('fkImgTextInput').getBoundingClientRect().width")
            check("the pop-up's own z-index is above the dialog overlay's", popup_z > overlay_z, (popup_z, overlay_z))
            check("opening the keyboard never changes the Text box's own layout width", rect_before == rect_after, (rect_before, rect_after))
            page2.close()

            print("\n# Keyboard pop-up: a chip button types into the Text box at the cursor, Preview updates live")
            page3 = open_dialog_with_first_result({"text": "x = b", "uncertain": []})
            page3.click("#fkImgKbBtn")
            page3.evaluate("document.getElementById('fkImgTextInput').setSelectionRange(5, 5)")  # caret at the very end
            page3.evaluate("""() => {
                const btn = Array.from(document.querySelectorAll('#fkImgKbPopupBody .fk-chip'))
                    .find(b => b.textContent === '\u03b1');
                btn.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));
                btn.click();
            }""")
            value_after = page3.evaluate("document.getElementById('fkImgTextInput').value")
            check("the Greek-letter chip inserted at the caret", value_after == "x = b\u03b1", value_after)
            preview_html3 = page3.evaluate("document.getElementById('fkImgPreview').innerHTML")
            check("the dialog's own live preview updated to include the inserted character", "\u03b1" in preview_html3, preview_html3)
            page3.close()

            print("\n# Keyboard pop-up: Sub on a selected letter wraps it in the '_{...}' marker (Part C, through this same pop-up)")
            page4 = open_dialog_with_first_result({"text": "nA = 1", "uncertain": []})
            page4.click("#fkImgKbBtn")
            page4.evaluate("document.getElementById('fkImgTextInput').setSelectionRange(1, 2)")  # "A" selected
            page4.evaluate("""() => {
                const btn = Array.from(document.querySelectorAll('#fkImgKbPopupBody .fk-chip-action'))
                    .find(b => b.textContent === 'Sub');
                btn.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));
                btn.click();
            }""")
            value4 = page4.evaluate("document.getElementById('fkImgTextInput').value")
            check("the selected letter is wrapped in the subscript marker, not left unchanged", value4 == "n_{A} = 1", value4)
            page4.close()

            print("\n# Keyboard pop-up: the Text box stays freely editable while the pop-up is open")
            page5 = open_dialog_with_first_result({"text": "z", "uncertain": []})
            page5.click("#fkImgKbBtn")
            page5.fill("#fkImgTextInput", "typed while keyboard is open")
            check("typing directly into the Text box still works with the pop-up open",
                  page5.evaluate("document.getElementById('fkImgTextInput').value") == "typed while keyboard is open")
            page5.close()

            print("\n# Keyboard pop-up: closes on its own close button")
            page6 = open_dialog_with_first_result({"text": "x", "uncertain": []})
            page6.click("#fkImgKbBtn")
            check("open after clicking Keyboard", page6.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            page6.click(".fk-img-kb-popup-close")
            check("closed after clicking its own close button", not page6.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            check("the dialog itself is still open", page6.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            page6.close()

            print("\n# Keyboard pop-up: closes on an outside click, without closing the dialog underneath it")
            page7 = open_dialog_with_first_result({"text": "x", "uncertain": []})
            page7.click("#fkImgKbBtn")
            check("open after clicking Keyboard", page7.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            page7.click("#fkImgPreview")  # a click elsewhere in the dialog, outside the pop-up
            check("the pop-up closed on the outside click", not page7.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            check("the dialog itself stayed open", page7.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            page7.close()

            print("\n# Keyboard pop-up: Esc closes just the pop-up, never the whole dialog underneath it")
            page8 = open_dialog_with_first_result({"text": "x", "uncertain": []})
            page8.click("#fkImgKbBtn")
            check("open after clicking Keyboard", page8.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            page8.keyboard.press("Escape")
            check("Esc closed the pop-up", not page8.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            check("Esc did NOT close the whole dialog while the pop-up was open", page8.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            # A SECOND Esc, focused on the Text box (the realistic "admin is editing, presses Esc to
            # cancel" flow) with the pop-up already closed, must still close the whole dialog --
            # confirming the pop-up's own Esc handler doesn't linger and swallow Esc afterward.
            page8.click("#fkImgTextInput")
            page8.keyboard.press("Escape")
            check("a second Esc (pop-up already closed) still closes the whole dialog as before",
                  not page8.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            page8.close()

            print("\n# Keyboard pop-up: opening a fresh dialog never leaves a stray pop-up open from a previous session")
            page9 = open_dialog_with_first_result({"text": "x", "uncertain": []})
            page9.click("#fkImgKbBtn")
            check("open after clicking Keyboard", page9.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            page9.evaluate("fkImgCancel()")
            page9.evaluate(MOCK_FORMULA_ENDPOINT_SEQUENCE, [{"status": 200, "body": {"text": "y", "uncertain": []}}])
            page9.evaluate(DISPATCH_IMAGE_PASTE, make_png_data_url())
            page9.wait_for_function("!!document.getElementById('fkImgOverlay').classList.contains('open')", timeout=5000)
            check("the keyboard pop-up is closed again once a fresh dialog is opened",
                  not page9.evaluate("document.getElementById('fkImgKbPopup').classList.contains('open')"))
            page9.close()

            # ---------------- Re-read ----------------
            print("\n# Re-read: re-runs the same image, replaces Text/Preview only once the new result arrives")
            page10 = open_dialog_with_first_result({"text": "first read", "uncertain": []})
            first_call = page10.evaluate("window.__formulaCalls[0].data")
            page10.evaluate(MOCK_FORMULA_ENDPOINT_SEQUENCE, [{"status": 200, "body": {"text": "second, re-read result", "uncertain": []}}])
            page10.click("#fkImgRereadBtn")
            page10.wait_for_function("document.getElementById('fkImgTextInput').value === 'second, re-read result'", timeout=5000)
            check("Re-read sent the SAME image bytes as the original read", page10.evaluate("window.__formulaCalls[0].data") == first_call)
            check("the dialog is still open after Re-read", page10.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            preview10 = page10.evaluate("document.getElementById('fkImgPreview').textContent")
            check("the Preview panel reflects the re-read's own new text", "second, re-read result" in preview10, preview10)
            page10.close()

            print("\n# Re-read: shows a loading state and disables itself while in flight")
            page11 = open_dialog_with_first_result({"text": "first read", "uncertain": []})
            page11.evaluate("""() => {
                window.__resolveReread = null;
                const p = new Promise(r => { window.__resolveReread = r; });
                const origFetch = window.fetch;
                window.fetch = async (url, opts) => {
                    const u = String(url);
                    if (u.endsWith('/admin/ncert-formula-from-image')) {
                        await p;
                        return new Response(JSON.stringify({ text: 'unblocked read', uncertain: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                    }
                    return origFetch(url, opts);
                };
            }""")
            page11.click("#fkImgRereadBtn")
            page11.wait_for_function("document.getElementById('fkImgRereadBtn').disabled === true", timeout=5000)
            check("Re-read disables its own button while the request is in flight",
                  page11.evaluate("document.getElementById('fkImgRereadBtn').disabled"))
            check("the Text box still shows the ORIGINAL text while Re-read is in flight (never cleared up front)",
                  page11.evaluate("document.getElementById('fkImgTextInput').value") == "first read")
            page11.evaluate("window.__resolveReread()")
            page11.wait_for_function("document.getElementById('fkImgTextInput').value === 'unblocked read'", timeout=5000)
            check("Re-read's own button is re-enabled once the request resolves",
                  not page11.evaluate("document.getElementById('fkImgRereadBtn').disabled"))
            page11.close()

            print("\n# Re-read: a failure keeps the current text exactly as it was, and shows the notice")
            page12 = open_dialog_with_first_result({"text": "keep me exactly as I am", "uncertain": []})
            page12.evaluate(MOCK_FORMULA_ENDPOINT_SEQUENCE, [{"status": 200, "body": {"error": "Something went wrong reading this image. Try again."}}])
            page12.click("#fkImgRereadBtn")
            page12.wait_for_function("document.getElementById('fkImgNotice').style.display !== 'none'", timeout=5000)
            check("the failure notice is shown", "went wrong" in page12.evaluate("document.getElementById('fkImgNotice').textContent"))
            check("the Text box keeps the exact text it had before the failed Re-read",
                  page12.evaluate("document.getElementById('fkImgTextInput').value") == "keep me exactly as I am")
            check("the Text box is re-enabled (not left stuck disabled) after the failure",
                  not page12.evaluate("document.getElementById('fkImgTextInput').disabled"))
            page12.close()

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
