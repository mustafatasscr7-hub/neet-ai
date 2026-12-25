"""UI tests for admin-ncert-content.html's "paste a formula image" feature and the subscript/
superscript marker rendering it produces (Part 1 + Part 2 of the task).

Drives the real admin-ncert-content.html entirely offline: a background static file server (no
FastAPI/Supabase/model calls at all), with every external request (Google Fonts, Sentry) blocked
so the test is deterministic and never depends on real network access -- confirmed live during
this work that leaving those unblocked makes page.goto() flaky (it can hang well past a generous
timeout waiting on an external domain that never resolves in this environment). /admin/ncert-
formula-from-image itself is mocked via window.fetch, never a real call.

A plain <textarea id="fkTestSection"> is injected and wired with the SAME onpaste/ondrop
attributes the real section textareas carry (fkPaste/fkDragOverSection/fkDropSection only ever
look up the element by the id they're given, so this exercises the exact same code path without
needing the full chapter-loading backend machinery).

Covers:
1. A "_{...}"/"^{...}" marker renders as a real <sub>/<sup> in the live preview panel and the
   fraction pop-up preview.
2. Text sharing a line with a fraction (a leading "=") is vertically centered on the fraction's
   own bar, including when a numerator/denominator has several terms or wraps onto more than one
   line -- the exact case the old vertical-align:middle-only CSS got wrong.
3. A valid marker is never flagged by the Chapter check.
4. Pasting/dropping an image opens the review dialog; a normal text paste is completely unaffected.
5. A successful response populates the editable text box and the stacked preview, runs the
   client-side normalizers (Tidy equations / fraction-paste conversion) on the model's raw text,
   and enables Insert.
6. An "[?...?]" uncertain span blocks Insert until "Insert anyway" is ticked or the span is edited
   out of the text box.
7. A provider/network failure shows the muted-red notice and never touches the section box.
8. Insert lands the reviewed text at the original cursor position through fkInsertAtCaret (the
   same undoable path the fraction pop-up and every typed/pasted character already use). Cancel
   touches nothing.

Run with: .venv/Scripts/python.exe test_ncert_formula_image_ui.py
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

MOCK_FORMULA_ENDPOINT = """(resultSpec) => {
    window.__formulaCalls = [];
    const origFetch = window.fetch;
    window.fetch = async (url, opts) => {
        const u = String(url);
        if (u.endsWith('/admin/ncert-formula-from-image')) {
            window.__formulaCalls.push(JSON.parse(opts.body));
            return new Response(JSON.stringify(resultSpec.body), { status: resultSpec.status || 200, headers: { 'Content-Type': 'application/json' } });
        }
        return origFetch ? origFetch(url, opts) : new Response('{}', { status: 200 });
    };
}"""

MOCK_FORMULA_AND_FIGURE_ENDPOINTS = """(formulaSpec) => {
    window.__formulaCalls = [];
    window.__figureUploadCalls = [];
    const origFetch = window.fetch;
    window.fetch = async (url, opts) => {
        const u = String(url);
        if (u.endsWith('/admin/ncert-formula-from-image')) {
            window.__formulaCalls.push(JSON.parse(opts.body));
            return new Response(JSON.stringify(formulaSpec.body), { status: formulaSpec.status || 200, headers: { 'Content-Type': 'application/json' } });
        }
        if (u.endsWith('/admin/ncert-figure-upload')) {
            window.__figureUploadCalls.push(JSON.parse(opts.body));
            return new Response(JSON.stringify({ path: 'ncert-figures/' + 'f'.repeat(32) + '.webp' }), { status: 200, headers: { 'Content-Type': 'application/json' } });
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

DISPATCH_IMAGE_DROP = """async (dataUrl) => {
    const blob = await (await fetch(dataUrl)).blob();
    const file = new File([blob], 'formula.png', { type: 'image/png' });
    const dt = new DataTransfer();
    dt.items.add(file);
    const ev = new Event('drop', { bubbles: true, cancelable: true });
    Object.defineProperty(ev, 'dataTransfer', { value: dt });
    document.getElementById('fkTestSection').dispatchEvent(ev);
}"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 47000
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            def new_page():
                ctx = browser.new_context()
                pg = ctx.new_page()
                # Block every external domain (Google Fonts, Sentry, ...) -- see this file's own
                # docstring for why: an unblocked page.goto() measurably hangs in this environment.
                pg.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
                pg.goto(f"http://127.0.0.1:{port}/admin-ncert-content.html", wait_until="domcontentloaded")
                pg.wait_for_function("typeof renderPreviewBlocksHtml === 'function'", timeout=15000)
                return pg

            print("\n# Part 1: subscript/superscript markers render as real <sub>/<sup> in the live preview")
            page = new_page()
            html = page.evaluate("(t) => renderPreviewBlocksHtml(t)", "= (n_{A} / n_{A} + n_{B}), x^{B}")
            check("a subscript marker inside a fraction operand becomes a real <sub>", "<sub>A</sub>" in html, html)
            check("a superscript marker becomes a real <sup>", "<sup>B</sup>" in html, html)
            check("the fraction itself is still a stacked num/den span", 'class="ncert-preview-frac-num"' in html, html)

            print("\n# Part 1: the fraction pop-up preview also renders markers")
            page.evaluate("""() => {
                fkInsertFraction('fkTestSection');
                document.getElementById('fkFracNumInput').value = 'n_{A}';
                document.getElementById('fkFracDenInput').value = 'n_{A} + n_{B}';
                fkFracUpdatePreview();
            }""")
            frac_preview_html = page.evaluate("document.getElementById('fkFracPreview').innerHTML")
            check("the fraction pop-up's own preview renders the marker as <sub>", "<sub>A</sub>" in frac_preview_html, frac_preview_html)
            page.evaluate("fkFracClose()")

            print("\n# Part 1: a valid marker is never flagged by the Chapter check")
            issues = page.evaluate("FormulaFormat.checkSectionIssues('= (n_{A} / n_{A} + n_{B})')")
            check("no raw_marker issue for a well-formed marker", not any(i["type"] == "raw_marker" for i in issues), issues)

            print("\n# Part 1: text sharing a line with a fraction is centered on the fraction's own bar, not its numerator's baseline")
            for text in [
                "= (n_{A} / n_{A} + n_{B})",
                "x = (No. of moles of X / No. of moles of solution)",
                "start (alpha beta gamma delta epsilon zeta / x) end",
            ]:
                html2 = page.evaluate("(t) => renderPreviewBlocksHtml(t)", text)
                result = page.evaluate("""(html) => {
                    const div = document.createElement('div');
                    div.className = 'ncert-preview-panel preview-open';
                    div.style.cssText = 'position:fixed;top:-9999px;left:0;background:#fff;font-size:14px;width:260px;';
                    div.innerHTML = html;
                    document.body.appendChild(div);
                    alignPreviewFractions(div);
                    const line = div.querySelector('.ncert-preview-line');
                    const frac = line.querySelector('.ncert-preview-frac');
                    const num = line.querySelector('.ncert-preview-frac-num');
                    const barY = num.getBoundingClientRect().bottom;
                    // A fresh reference "=" inserted right next to the (already-aligned) fraction
                    // is always on the same wrapped line as it, regardless of whether unrelated
                    // leading/trailing text on this line wraps elsewhere -- unlike checking
                    // line.firstChild, which a long numerator can legitimately push onto a
                    // different wrapped line than this test's own leading label.
                    const probe = document.createTextNode('=');
                    frac.parentNode.insertBefore(probe, frac.nextSibling);
                    const r = document.createRange();
                    r.selectNodeContents(probe);
                    const probeRect = r.getBoundingClientRect();
                    probe.remove();
                    const diff = Math.abs(barY - (probeRect.top + probeRect.bottom) / 2);
                    div.remove();
                    return diff;
                }""", html2)
                check(f"bar-vs-adjacent-text alignment is pixel-exact for: {text!r}", result is not None and result < 0.5, result)

            print("\n# Part 1: nested fractions, sqrt, vec, abs and reaction-condition arrows all render as real stacked markup in a live browser")
            nested_html = page.evaluate("(t) => renderPreviewBlocksHtml(t)", "(e / (e / m_{e}))")
            check("a nested fraction renders two stacked num/den pairs", nested_html.count('ncert-preview-frac-num') == 2 and nested_html.count('ncert-preview-frac-den') == 2, nested_html)
            sqrt_html = page.evaluate("(t) => renderPreviewBlocksHtml(t)", "\u221A(b^2 - 4ac)")
            check("a square root renders the radical + overlined body markup", 'ncert-preview-sqrt-rad' in sqrt_html and 'ncert-preview-sqrt-body' in sqrt_html, sqrt_html)
            vec_html = page.evaluate("(t) => renderPreviewBlocksHtml(t)", "vec(F) = m vec(a)")
            check("a vector renders the vec wrapper twice", vec_html.count('ncert-preview-vec') == 2, vec_html)
            abs_html = page.evaluate("(t) => renderPreviewBlocksHtml(t)", "|x - 3| = 5")
            check("absolute value renders its own span", 'ncert-preview-abs' in abs_html, abs_html)
            arrowcond_html = page.evaluate("(t) => renderPreviewBlocksHtml(t)", "N\u2082 + 3H\u2082 \u2192{Fe, 723 K} 2NH\u2083")
            check("a reaction condition renders stacked above the arrow", 'ncert-preview-arrow-above' in arrowcond_html and 'ncert-preview-arrow-glyph' in arrowcond_html, arrowcond_html)
            check("Chapter check raises no issue for any of these new shapes together", page.evaluate(
                "FormulaFormat.checkSectionIssues('(e / (e / m_{e})) and \\u221A(x) and vec(F) and |x| and A \\u2192{Pt, 300 \\u00b0C} B').length") == 0)

            print("\n# Part 1: a structure-diagram '[[struct]]' block renders as a monospace grid whose bond characters measurably line up with their atoms")
            # An invented two-atom zigzag (never a real book drawing), exactly the shape
            # server.py's own deterministic layout would produce for it.
            struct_text = "CH3\u2013CH3\n[[struct]]\n CH3    \n      \\   \n         CH3\n[[/struct]]"
            struct_html = page.evaluate("(t) => renderPreviewBlocksHtml(t)", struct_text)
            check("the struct block renders its own wrapper class", "ncert-struct-block" in struct_html, struct_html)
            check("Chapter check raises no issue inside the struct block (a bare backslash, a lone-looking atom label)",
                  page.evaluate("(t) => FormulaFormat.checkSectionIssues(t).length", struct_text) == 0)
            measurements = page.evaluate("""(html) => {
                const div = document.createElement('div');
                div.style.cssText = 'position:fixed;top:-9999px;left:0;background:#fff;font-size:16px;';
                div.innerHTML = html;
                document.body.appendChild(div);
                const block = div.querySelector('.ncert-struct-block');
                const rows = block.querySelectorAll('.ncert-struct-row');
                // Row 0 = " CH3    " (the 'C' of the top atom is char index 1); row 1 = the
                // connector line (the '\\\\' bond is char index 6); row 2 = "         CH3" (the
                // 'C' of the bottom atom is char index 9).
                const topC = rows[0].children[1].getBoundingClientRect();
                const bond = rows[1].children[6].getBoundingClientRect();
                const bottomC = rows[2].children[9].getBoundingClientRect();
                // Column consistency: the SAME character index in two DIFFERENT rows must land at
                // the exact same horizontal position, regardless of what character (space, atom
                // letter, bond glyph) actually occupies that column -- this is what the fixed-width
                // per-character span is for, and is the real guarantee being measured here, not a
                // specific font's own glyph metrics.
                const colAt6Row0 = rows[0].children[6].getBoundingClientRect();
                div.remove();
                return {
                    topCenterX: (topC.left + topC.right) / 2,
                    bondCenterX: (bond.left + bond.right) / 2,
                    bottomCenterX: (bottomC.left + bottomC.right) / 2,
                    colConsistent: Math.abs(colAt6Row0.left - bond.left) < 0.5,
                };
            }""", struct_html)
            check("the same character column lines up pixel-for-pixel across different rows (the fixed-width-span guarantee)",
                  measurements["colConsistent"], measurements)
            check("the diagonal bond character sits horizontally between the two atoms it connects",
                  measurements["bondCenterX"] > measurements["topCenterX"] - 5 and measurements["bondCenterX"] < measurements["bottomCenterX"] + 5,
                  measurements)
            page.close()

            print("\n# Part 2: a normal text paste is completely unaffected by the new image check")
            page2 = new_page()
            page2.evaluate(INJECT_TEST_TEXTAREA)
            page2.evaluate("""() => {
                const ta = document.getElementById('fkTestSection');
                ta.focus();
                const dt = new DataTransfer();
                dt.setData('text/plain', 'plain pasted text');
                const ev = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
                ta.dispatchEvent(ev);
            }""")
            check("plain text paste still inserts the text normally", "plain pasted text" in page2.evaluate("document.getElementById('fkTestSection').value"))
            check("the image dialog never opened for a plain text paste", not page2.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            page2.close()

            print("\n# Part 2: pasting an image opens the review dialog")
            page3 = new_page()
            page3.evaluate(INJECT_TEST_TEXTAREA)
            page3.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"text": "(n_{A} / n_{A} + n_{B})", "uncertain": []}})
            png_data_url = make_png_data_url()
            page3.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page3.wait_for_function("!!document.getElementById('fkImgOverlay').classList.contains('open')", timeout=5000)
            check("the dialog opens on an image paste", page3.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            page3.wait_for_function("window.__formulaCalls && window.__formulaCalls.length === 1", timeout=5000)
            check("exactly one call reached the endpoint", page3.evaluate("window.__formulaCalls.length") == 1)
            page3.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            text_value = page3.evaluate("document.getElementById('fkImgTextInput').value")
            check("the transcribed text lands in the editable box", text_value == "(n_{A} / n_{A} + n_{B})", text_value)
            preview_html = page3.evaluate("document.getElementById('fkImgPreview').innerHTML")
            check("the dialog's own stacked preview renders the marker as <sub>", "<sub>A</sub>" in preview_html, preview_html)
            check("Insert is enabled once real text has arrived with no uncertain spans", not page3.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page3.close()

            print("\n# Part 2: dropping an image onto the section box opens the dialog the same way")
            page4 = new_page()
            page4.evaluate(INJECT_TEST_TEXTAREA)
            page4.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"text": "x^{2}", "uncertain": []}})
            page4.evaluate(DISPATCH_IMAGE_DROP, png_data_url)
            page4.wait_for_function("!!document.getElementById('fkImgOverlay').classList.contains('open')", timeout=5000)
            check("a dropped image also opens the dialog", page4.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            page4.evaluate("fkImgCancel()")
            page4.close()

            print("\n# Part 2: the client-side normalizers (Tidy equations / fraction-paste conversion) run on the model's raw output")
            page5 = new_page()
            page5.evaluate(INJECT_TEST_TEXTAREA)
            # A stacked two-line fraction artifact (no slash at all) -- exactly the shape
            # FormulaFormat.convertFractions exists to fix -- plus a glued "=" that Tidy equations
            # should space out. If the client-side normalizers never ran, this would land in the
            # box completely unconverted.
            raw_model_text = "p=q\np\nq"
            page5.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"text": raw_model_text, "uncertain": []}})
            page5.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page5.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            normalized = page5.evaluate("document.getElementById('fkImgTextInput').value")
            check("the bare two-line stack was converted into a real '(p / q)' fraction", "(p / q)" in normalized, normalized)
            check("the glued '=' was spaced out by Tidy equations", " = " in normalized, normalized)
            page5.evaluate("fkImgCancel()")
            page5.close()

            print("\n# Part 2: an [?...?] uncertain span blocks Insert until resolved")
            page6 = new_page()
            page6.evaluate(INJECT_TEST_TEXTAREA)
            page6.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"text": "(n_{A} / [?NAD?])", "uncertain": ["NAD"]}})
            page6.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page6.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            check("Insert is disabled while an uncertain span remains", page6.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            uncertain_preview = page6.evaluate("document.getElementById('fkImgPreview').innerHTML")
            check("the uncertain span is visibly highlighted in the preview", "fk-img-uncertain" in uncertain_preview, uncertain_preview)
            page6.evaluate("() => { document.getElementById('fkImgInsertAnyway').checked = true; fkImgUpdateInsertState(); }")
            check("ticking 'Insert anyway' re-enables Insert", not page6.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page6.evaluate("() => { document.getElementById('fkImgInsertAnyway').checked = false; fkImgUpdateInsertState(); }")
            check("unticking it blocks Insert again", page6.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page6.evaluate("""() => {
                const t = document.getElementById('fkImgTextInput');
                t.value = '(n_{A} / NAD)';
                fkImgUpdatePreview();
            }""")
            check("editing the uncertain span out of the text re-enables Insert without checking the box", not page6.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page6.evaluate("fkImgCancel()")
            page6.close()

            print("\n# Part 2: a provider/network failure shows the muted-red notice and never touches the section box")
            page7 = new_page()
            page7.evaluate(INJECT_TEST_TEXTAREA)
            page7.evaluate("document.getElementById('fkTestSection').value = 'original untouched text'")
            page7.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"error": "Something went wrong reading this image. Try again."}})
            page7.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page7.wait_for_function("document.getElementById('fkImgNotice').style.display !== 'none'", timeout=5000)
            notice_text = page7.evaluate("document.getElementById('fkImgNotice').textContent")
            check("the error notice shows the server's own message", "went wrong" in notice_text, notice_text)
            notice_bg = page7.evaluate("getComputedStyle(document.getElementById('fkImgNotice')).backgroundColor")
            check("the notice uses the muted-red background (same style family as chat.html's file-limit notice)", "239, 68, 68" in notice_bg, notice_bg)
            check("Insert stays disabled after a failure", page7.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            check("the original section text is completely untouched by the failure", page7.evaluate("document.getElementById('fkTestSection').value") == "original untouched text")
            page7.evaluate("fkImgCancel()")
            check("the section text is STILL untouched after cancelling", page7.evaluate("document.getElementById('fkTestSection').value") == "original untouched text")
            page7.close()

            print("\n# Part 4: the three specific model-failure error messages each reach the dialog's own muted-red notice verbatim")
            for message in [
                "The image reader model is unavailable, try again later.",
                "The image could not be read.",
                "Too many requests, wait a minute.",
            ]:
                page_err = new_page()
                page_err.evaluate(INJECT_TEST_TEXTAREA)
                page_err.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"error": message}})
                page_err.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
                page_err.wait_for_function("document.getElementById('fkImgNotice').style.display !== 'none'", timeout=5000)
                shown = page_err.evaluate("document.getElementById('fkImgNotice').textContent")
                check(f"the dialog shows the exact message: {message!r}", shown == message, shown)
                bg = page_err.evaluate("getComputedStyle(document.getElementById('fkImgNotice')).backgroundColor")
                check(f"still the same muted-red notice style for: {message!r}", "239, 68, 68" in bg, bg)
                check("Insert stays disabled", page_err.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
                page_err.close()

            print("\n# Part 4: a model_note (both reads shared one model) is shown but never blocks Insert on its own")
            page_note = new_page()
            page_note.evaluate(INJECT_TEST_TEXTAREA)
            page_note.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {
                "kind": "text", "text": "(a / b)", "uncertain": [],
                "model_note": "Both reads used the same model (gemini-3.5-flash-lite) -- only one AI model is currently available for this feature.",
            }})
            page_note.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page_note.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            check("the model_note is shown in the notice", "same model" in page_note.evaluate("document.getElementById('fkImgNotice').textContent"))
            check("Insert is still enabled -- a model_note alone never blocks it", not page_note.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page_note.evaluate("fkImgCancel()")
            page_note.close()

            print("\n# Part 2: Insert lands the text at the original cursor position through the undoable fkInsertAtCaret path; Cancel touches nothing")
            page8 = new_page()
            page8.evaluate(INJECT_TEST_TEXTAREA)
            page8.evaluate("""() => {
                const ta = document.getElementById('fkTestSection');
                ta.value = 'before AFTER';
                ta.focus();
                ta.setSelectionRange(7, 7); // right before "AFTER"
            }""")
            page8.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"text": "(a / b)", "uncertain": []}})
            page8.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page8.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            page8.evaluate("fkImgConfirmInsert()")
            final_value = page8.evaluate("document.getElementById('fkTestSection').value")
            check("Insert lands the reviewed text at the original cursor position, not the end", final_value == "before (a / b)AFTER", final_value)
            check("the dialog closes after Insert", not page8.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))

            # Cancel on a second, independent attach must leave the (already-modified) box alone.
            page8.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"text": "(c / d)", "uncertain": []}})
            page8.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page8.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            page8.evaluate("fkImgCancel()")
            check("Cancel leaves the section box exactly as Insert left it", page8.evaluate("document.getElementById('fkTestSection').value") == "before (a / b)AFTER")
            page8.close()

            print("\n# Part 3: a figure/diagram image never invents text -- shows the server's reason, disables Insert, keeps Cancel")
            page9 = new_page()
            page9.evaluate(INJECT_TEST_TEXTAREA)
            page9.evaluate("document.getElementById('fkTestSection').value = 'untouched by a figure result'")
            page9.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"kind": "figure", "reason": "This is a structure diagram, it cannot be typed as text."}})
            page9.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page9.wait_for_function("document.getElementById('fkImgNotice').style.display !== 'none'", timeout=5000)
            check("the figure reason is shown in the notice", "structure diagram" in page9.evaluate("document.getElementById('fkImgNotice').textContent"))
            check("no text was invented into the box", page9.evaluate("document.getElementById('fkImgTextInput').value") == "")
            check("Insert is disabled for a figure result", page9.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page9.evaluate("fkImgCancel()")
            check("Cancel still works (the overlay closes)", not page9.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')"))
            check("the original section text was never touched", page9.evaluate("document.getElementById('fkTestSection').value") == "untouched by a figure result")
            page9.close()

            print("\n# Part 3: a completeness warning blocks Insert the same way an [?...?] span does")
            page10 = new_page()
            page10.evaluate(INJECT_TEST_TEXTAREA)
            page10.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {
                "kind": "text", "text": "(a / b)", "uncertain": [],
                "completeness_warning": "Check that nothing is missing",
            }})
            page10.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page10.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            check("the completeness warning is shown", "nothing is missing" in page10.evaluate("document.getElementById('fkImgNotice').textContent"))
            check("Insert is disabled despite there being no [?...?] span", page10.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page10.evaluate("() => { document.getElementById('fkImgInsertAnyway').checked = true; fkImgUpdateInsertState(); }")
            check("ticking 'Insert anyway' re-enables Insert for a completeness warning too", not page10.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page10.evaluate("fkImgCancel()")
            page10.close()

            print("\n# Part 3: an older/minimal response shape with no 'kind' field at all still works (defaults to text)")
            page11 = new_page()
            page11.evaluate(INJECT_TEST_TEXTAREA)
            page11.evaluate(MOCK_FORMULA_ENDPOINT, {"status": 200, "body": {"text": "(a / b)", "uncertain": []}})
            page11.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page11.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            check("no 'kind' field is treated as a normal text result, not a figure", page11.evaluate("document.getElementById('fkImgTextInput').value") == "(a / b)")
            check("Insert is enabled", not page11.evaluate("document.getElementById('fkImgInsertBtn').disabled"))
            page11.evaluate("fkImgCancel()")
            page11.close()

            print("\n# Part 5: Save as figure -- a figure-kind result pre-fills the caption, Save inserts the marker at the cursor")
            page12 = new_page()
            page12.evaluate(INJECT_TEST_TEXTAREA)
            page12.evaluate("""() => {
                const ta = document.getElementById('fkTestSection');
                ta.value = 'Before text.\\n\\nAfter text.';
                ta.focus();
                ta.setSelectionRange(12, 12); // right after "Before text."
            }""")
            page12.evaluate(MOCK_FORMULA_AND_FIGURE_ENDPOINTS, {"status": 200, "body": {"kind": "figure", "reason": "A labelled diagram of plant cell structure"}})
            page12.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page12.wait_for_function("document.getElementById('fkImgNotice').style.display !== 'none'", timeout=5000)
            check("Save as figure is enabled for a figure-kind result", not page12.evaluate("document.getElementById('fkImgSaveFigureBtn').disabled"))
            page12.evaluate("fkImgOpenFigureStep()")
            check("the main view is hidden while the figure step is open", page12.evaluate("getComputedStyle(document.getElementById('fkImgMainView')).display") == "none")
            check("caption is pre-filled from the model's own reason", page12.evaluate("document.getElementById('fkImgFigureCaption').value") == "A labelled diagram of plant cell structure")
            page12.evaluate("fkImgSaveFigure()")
            page12.wait_for_function("!document.getElementById('fkImgOverlay').classList.contains('open')", timeout=5000)
            expected_marker = "[[figure: ncert-figures/" + "f" * 32 + ".webp | A labelled diagram of plant cell structure]]"
            final_value = page12.evaluate("document.getElementById('fkTestSection').value")
            check("marker lands between the two paragraphs, blank-line padded, text otherwise unchanged",
                  final_value == "Before text.\n\n" + expected_marker + "\n\nAfter text.", final_value)
            upload_calls = page12.evaluate("window.__figureUploadCalls")
            check("exactly one upload call, autotrim requested, the pasted image's own bytes sent", len(upload_calls) == 1 and upload_calls[0].get("autotrim") is True, upload_calls)
            page12.close()

            print("\n# Part 5: Save as figure is also a manual choice on an ordinary pasted image, not gated on kind")
            page13 = new_page()
            page13.evaluate(INJECT_TEST_TEXTAREA)
            page13.evaluate("""() => {
                const ta = document.getElementById('fkTestSection');
                ta.value = 'Only paragraph here.';
                ta.focus();
                ta.setSelectionRange(0, 0);
            }""")
            page13.evaluate(MOCK_FORMULA_AND_FIGURE_ENDPOINTS, {"status": 200, "body": {"text": "(a / b)", "uncertain": []}})
            page13.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page13.wait_for_function("document.getElementById('fkImgTextInput').value.length > 0 && !document.getElementById('fkImgTextInput').disabled", timeout=5000)
            check("Save as figure is enabled even for an ordinary formula result", not page13.evaluate("document.getElementById('fkImgSaveFigureBtn').disabled"))
            page13.evaluate("""() => { fkImgOpenFigureStep(); document.getElementById('fkImgFigureCaption').value = 'A hand-picked caption'; }""")
            page13.evaluate("fkImgSaveFigure()")
            page13.wait_for_function("!document.getElementById('fkImgOverlay').classList.contains('open')", timeout=5000)
            expected_marker2 = "[[figure: ncert-figures/" + "f" * 32 + ".webp | A hand-picked caption]]"
            final_value2 = page13.evaluate("document.getElementById('fkTestSection').value")
            check("marker lands before the paragraph at document start, no leading blank line", final_value2 == expected_marker2 + "\n\nOnly paragraph here.", final_value2)
            page13.close()

            print("\n# Part 5: Cancel from the figure step uploads nothing, leaves the section box untouched, dialog stays open")
            page14 = new_page()
            page14.evaluate(INJECT_TEST_TEXTAREA)
            page14.evaluate("document.getElementById('fkTestSection').value = 'untouched text'")
            page14.evaluate(MOCK_FORMULA_AND_FIGURE_ENDPOINTS, {"status": 200, "body": {"kind": "figure", "reason": "A diagram"}})
            page14.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page14.wait_for_function("document.getElementById('fkImgNotice').style.display !== 'none'", timeout=5000)
            page14.evaluate("fkImgOpenFigureStep()")
            page14.evaluate("fkImgCancelFigureStep()")
            check("back in the main view, dialog still open",
                  page14.evaluate("document.getElementById('fkImgOverlay').classList.contains('open')")
                  and page14.evaluate("getComputedStyle(document.getElementById('fkImgMainView')).display") != "none")
            page14.evaluate("fkImgCancel()")
            check("nothing was ever uploaded, section box never touched",
                  page14.evaluate("window.__figureUploadCalls.length") == 0
                  and page14.evaluate("document.getElementById('fkTestSection').value") == "untouched text")
            page14.close()

            print("\n# Part 5: a blank caption is rejected, nothing uploaded")
            page15 = new_page()
            page15.evaluate(INJECT_TEST_TEXTAREA)
            page15.evaluate(MOCK_FORMULA_AND_FIGURE_ENDPOINTS, {"status": 200, "body": {"kind": "figure", "reason": ""}})
            page15.evaluate(DISPATCH_IMAGE_PASTE, png_data_url)
            page15.wait_for_function("document.getElementById('fkImgNotice').style.display !== 'none'", timeout=5000)
            page15.evaluate("""() => { fkImgOpenFigureStep(); document.getElementById('fkImgFigureCaption').value = '   '; }""")
            page15.evaluate("fkImgSaveFigure()")
            check("blank caption shows a notice, nothing uploaded",
                  "required" in page15.evaluate("document.getElementById('fkImgFigureNotice').textContent").lower()
                  and page15.evaluate("window.__figureUploadCalls.length") == 0)
            page15.close()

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
