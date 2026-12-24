"""Regression test for a buffer-detach bug in chat.html's PDF attach path (regressed by 828af7e).

URGENT bug report: every PDF attach was broken. Root cause: getPdfPageCountWithTimeout (chat.html,
near the old line 4174/now ~4225) called `pdfjsLib.getDocument({ data: bytes }).promise`. Real
pdf.js runs its parser in an actual Worker (confirmed via a window.Worker spy, see
test_chat_pdf_attach_speed.py's own docstring), and getDocument({ data }) TRANSFERS the
ArrayBuffer to that Worker -- which detaches it in the caller's own context: confirmed live here,
a real Uint8Array passed this way has both .length and .buffer.byteLength become 0 the instant
that promise resolves. addPdfFile then called bytesToBase64(bytes) AFTER that await, on the now-
detached (zero-length) `bytes`, producing selectedPDF = 'data:application/pdf;base64,' with NO
content at all. Every attach was silently empty: /chat-pdf-upload would reject it server-side
("Only PDF attachments can be uploaded", surfaced as "Upload failed: Only PDF..." on the chip),
and had the server not caught it, the PDF sent alongside the /chat message would have been empty
too. Confirmed with an offline Playwright repro before this fix: a real 27-page/~9.5KB PDF
attached on a fresh page produced a 0-length base64 body.

Fix (addPdfFile): base64 is now built from `bytes` BEFORE it is ever handed to pdf.js (even as a
copy), and pdf.js only ever receives an independent copy (bytes.slice()), never `bytes` itself --
so neither future reordering nor the Worker-transfer detach can corrupt what actually gets sent.
A belt-and-suspenders guard right after the page-count step re-checks bytes.length === file.size
and that the base64 starts with PDF_BASE64_MAGIC ("JVBERi0", the base64 of "%PDF-" + the version
digit the PDF spec always requires right after the dash) -- a future regression of this same
shape rebuilds bytes/base64 straight from the file rather than ever attaching/sending empty
content, and bails entirely (no attach) if even a fresh read is still bad.

This test:
1. FAKE_PDFJS_THAT_ACTUALLY_DETACHES: a fake pdf.js whose getDocument({ data }) performs a REAL
   ArrayBuffer transfer (structuredClone(buf, { transfer: [buf] })), exactly like real pdf.js's
   Worker postMessage does -- unlike a fake that just reads `data` and returns canned metadata
   (which is what let this regression slip through originally: it never actually detached
   anything, so a content-integrity bug in the surrounding code had nothing to trip it). Used for
   a fast, fully offline check of the exact detach scenario.
2. A second scenario against the REAL vendored pdf.js (/vendor/pdfjs, no fake at all) with a real
   generated 27-page PDF -- the actual end-to-end path a student hits.
3. Both scenarios assert: selectedPDF's base64 decodes to EXACTLY the original file bytes (same
   length and same sha256), starts with %PDF-, the /chat-pdf-upload request body carries the
   full data, and the /chat request body (options.pdf) carries the full data too.
4. Limit/notice and guest-attach behavior are unaffected -- see test_chat_pdf_attach_speed.py and
   test_chat_pdf_attach_home_screen.py, both still green against this same fix.

Run with: .venv/Scripts/python.exe test_chat_pdf_attach_buffer_integrity.py
"""
import base64
import hashlib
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


def build_pdf(num_pages: int) -> bytes:
    """A real PDF with real per-page image content -- see test_chat_pdf_attach_speed.py's
    build_realistic_pdf, same shape."""
    import random
    import fitz
    from PIL import Image, ImageDraw, ImageFilter
    random.seed(7)
    doc = fitz.open()
    rect = fitz.Rect(0, 0, 595, 842)
    for i in range(num_pages):
        img = Image.new("RGB", (900, 1250), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        for _ in range(250):
            x0 = random.randint(0, 860)
            y0 = random.randint(0, 1220)
            gray = random.randint(20, 90)
            draw.rectangle([x0, y0, x0 + random.randint(20, 220), y0 + random.randint(6, 14)], fill=(gray, gray, gray))
        img = img.filter(ImageFilter.GaussianBlur(0.6))
        buf_ = __import__("io").BytesIO()
        img.save(buf_, format="JPEG", quality=80)
        page = doc.new_page(width=595, height=842)
        page.insert_image(rect, stream=buf_.getvalue())
        page.insert_text((40, 40), f"page {i + 1}/{num_pages}", fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


def serve(directory, port):
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=directory, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def set_pdf_input_file(page, pdf_bytes, name="practice.pdf"):
    page.set_input_files("#pdfInput", files=[{"name": name, "mimeType": "application/pdf", "buffer": pdf_bytes}])


def wait_settled(page, timeout=15000):
    page.wait_for_function(
        "typeof selectedPDFStatus === 'string' && selectedPDFStatus !== 'uploading'", timeout=timeout
    )


# `client` is a top-level const in chat.html's classic (non-module) inline script -- reachable by
# name from page.evaluate, which runs in the same global lexical scope as every classic <script>.
def mock_logged_in_session_and_capture_upload(page):
    page.evaluate("""() => {
        client.auth.getSession = async () => ({ data: { session: { access_token: 'faketoken', user: { id: 'fake-user-id' } } } });
        window.__uploadRequestBody = null;
        window.__chatRequestBody = null;
        const origFetch = window.fetch;
        window.fetch = async (url, opts) => {
            const u = String(url);
            if (u.endsWith('/chat-pdf-upload')) {
                window.__uploadRequestBody = JSON.parse(opts.body);
                return new Response(JSON.stringify({ ref: 'chat-upload://fake-ref.pdf' }), { status: 200, headers: { 'Content-Type': 'application/json' } });
            }
            if (u.endsWith('/chat')) {
                window.__chatRequestBody = JSON.parse(opts.body);
                return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
            }
            if (u.includes('/reply-availability')) {
                return new Response(JSON.stringify({ has_diagram: false, pyq_count: 0 }), { status: 200 });
            }
            return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
        };
    }""")


# Installs a fake pdf.js whose getDocument({ data }) ACTUALLY transfers (detaches) the
# ArrayBuffer it's handed -- structuredClone with a transfer list is a real, standard-compliant
# way to trigger the exact same detach a Worker postMessage transfer does, without needing a real
# Worker or the real vendored library at all. A fake that merely reads `data` and hands back
# canned metadata (the shape every OTHER scenario in test_chat_pdf_attach_speed.py already uses,
# for THOSE scenarios' own unrelated purposes) would never have caught this bug class.
INSTALL_DETACHING_FAKE_PDFJS = """(numPages) => {
    window.loadPdfJsLib = async function() {
        return {
            getDocument: function(opts) {
                const promise = (async () => {
                    if (opts && opts.data && opts.data.buffer) {
                        structuredClone(opts.data.buffer, { transfer: [opts.data.buffer] });
                    }
                    return {
                        numPages: numPages,
                        getPage: async () => ({
                            getViewport: () => ({ width: 10, height: 10 }),
                            render: () => ({ promise: Promise.resolve() })
                        }),
                        destroy: () => {}
                    };
                })();
                return { promise };
            }
        };
    };
}"""


def send_message(page, text="What is in this file?"):
    page.evaluate(
        """(text) => {
            const el = document.getElementById('userInput');
            if (el) { el.value = text; el.dispatchEvent(new Event('input')); }
            const welcomeEl = document.getElementById('welcomeInput');
            if (welcomeEl) { welcomeEl.value = text; welcomeEl.dispatchEvent(new Event('input')); }
            sendMessage();
        }""",
        text,
    )


def assert_integrity(page, label, pdf_bytes):
    original_sha = hashlib.sha256(pdf_bytes).hexdigest()
    b64 = page.evaluate("selectedPDF ? selectedPDF.split(',')[1] : null")
    check(f"[{label}] selectedPDF was actually set", b64 is not None)
    if b64 is None:
        return
    decoded = base64.b64decode(b64)
    check(f"[{label}] decoded length matches the original file exactly", len(decoded) == len(pdf_bytes),
          f"decoded={len(decoded)} original={len(pdf_bytes)}")
    check(f"[{label}] decoded sha256 matches the original file exactly",
          hashlib.sha256(decoded).hexdigest() == original_sha)
    check(f"[{label}] decoded content starts with the real PDF magic header", decoded.startswith(b"%PDF-"))

    send_message(page, "What is in this file?")
    page.wait_for_function("window.__uploadRequestBody !== null", timeout=10000)
    upload_body = page.evaluate("window.__uploadRequestBody")
    uploaded = base64.b64decode(upload_body["data"])
    check(f"[{label}] the /chat-pdf-upload request body carries the full, correct data",
          uploaded == pdf_bytes, f"uploaded={len(uploaded)} original={len(pdf_bytes)}")

    page.wait_for_function("window.__chatRequestBody !== null", timeout=10000)
    chat_body = page.evaluate("window.__chatRequestBody")
    check(f"[{label}] the /chat request carries the PDF field at all", bool(chat_body.get("pdf")))
    if chat_body.get("pdf"):
        chat_pdf = base64.b64decode(chat_body["pdf"])
        check(f"[{label}] the /chat message's own PDF payload carries the full, correct data",
              chat_pdf == pdf_bytes, f"sent={len(chat_pdf)} original={len(pdf_bytes)}")


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 31000
    httpd, thread = serve(HERE, port)
    pdf_bytes = build_pdf(27)
    print(f"Built a real 27-page PDF with image content: {len(pdf_bytes)} bytes")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            print("\n# A fake pdf.js that ACTUALLY detaches the buffer (real Worker-transfer semantics) -- attach must still carry full, correct content")
            page = browser.new_context(color_scheme="dark").new_page()
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            page.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": 10, "max_pages": 100})
            mock_logged_in_session_and_capture_upload(page)
            page.evaluate(INSTALL_DETACHING_FAKE_PDFJS, 27)
            set_pdf_input_file(page, pdf_bytes)
            wait_settled(page)
            check("[detaching fake] page count still read correctly despite the detach", page.evaluate("selectedPDFPages") == 27)
            assert_integrity(page, "detaching fake", pdf_bytes)

            print("\n# The REAL vendored pdf.js library, no fake at all, with a real 27-page PDF -- the actual end-to-end path")
            page2 = browser.new_context(color_scheme="dark").new_page()
            page2.goto(f"http://127.0.0.1:{port}/chat.html")
            page2.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            page2.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": 10, "max_pages": 100})
            mock_logged_in_session_and_capture_upload(page2)
            set_pdf_input_file(page2, pdf_bytes)
            wait_settled(page2)
            check("[real pdf.js] page count read correctly", page2.evaluate("selectedPDFPages") == 27)
            assert_integrity(page2, "real pdf.js", pdf_bytes)

            print("\n# Guest attach (no session) still never shown as failed, same as test_chat_pdf_attach_home_screen.py -- unaffected by this fix")
            page3 = browser.new_context(color_scheme="dark").new_page()
            page3.goto(f"http://127.0.0.1:{port}/chat.html")
            page3.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            page3.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": 10, "max_pages": 100})
            set_pdf_input_file(page3, pdf_bytes)
            wait_settled(page3)
            check("[guest] status is 'ok', not 'error'", page3.evaluate("selectedPDFStatus") == "ok")
            b64_guest = page3.evaluate("selectedPDF ? selectedPDF.split(',')[1] : null")
            check("[guest] attached content is still complete and correct even though it's never uploaded",
                  b64_guest is not None and base64.b64decode(b64_guest) == pdf_bytes)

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
