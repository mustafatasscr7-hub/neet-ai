"""Regression test for chat.html's PDF attach-time performance.

Bug report: attaching a valid 27-page/5MB PDF showed the composer chip as "PDF - Uploading..."
with a spinner for a very long time before it became ready. Measured with an offline timing
harness (real pdf.js, a real generated 27-page/~5MB PDF with real per-page image content, zero
source patching -- every number below comes from wrapping the relevant top-level functions/
prototype methods from the test side, since chat.html's classic non-module inline script puts
every top-level `function` declaration on `window`):

  step                          11dca91 (pre-ca472b0)   ca472b0        after this fix
  ---------------------------   ----------------------  -------------  --------------
  file read                     ~27-34 ms (readAsDataURL, same either way for the thumbnail's own small blob)
  pdf.js lib load (cold)        ~37-50 ms                (same order of magnitude in all three -- unaffected)
  pdf.js doc open (no render)   not on the attach path    ~145-177 ms    ~145-177 ms (unavoidable: a page-
                                 at all (no page-count                                count gate before attach
                                 gate existed yet)                                    needs the doc open)
  base64 decode for pdf.js      not applicable            ~31-35 ms      0 ms (removed -- pdf.js now reads
  (dataUrlToBytes's atob loop)                                           the same bytes file.arrayBuffer()
                                                                          already has, never re-decoded)
  first-page render + encode    not on the attach path    ~40-55 ms      0 ms on the attach path (deferred
  (canvas render + toBlob)      (ran in the background                  to AFTER the chip already shows
                                 after the chip appeared)                ready -- see renderPdfThumbnailFromDoc)
  --------------------------------------------------------------------------------------------
  time from addPdfFile's own    ~1-27 ms                  ~290-320 ms    ~145-211 ms
  first line to the chip
  showing ready (not .chat-
  pdf-chip-uploading)

ca472b0 DID make this slower: it moved the full extractPdfPreview call (open + render + encode,
previously kicked off in the BACKGROUND right after the chip appeared) to run BEFORE the chip
could appear at all, so renderPage/toBlob -- the two steps whose cost scales with how visually
dense a real page is, unlike a synthetic test page -- now sat squarely in the attach's own
critical path. This fix (see chat.html's addPdfFile/getPdfPageCountWithTimeout/
renderPdfThumbnailFromDoc/bytesToBase64):

1. Reads the file's bytes ONCE (file.arrayBuffer()) and reuses them for both pdf.js (no base64
   round-trip at all -- no more encode-then-decode) and the base64 chat.html still needs to send/
   persist the PDF (derived from the SAME bytes via bytesToBase64's chunked encoder, never a
   byte-at-a-time loop or one giant String.fromCharCode(...bytes) call).
2. Opens the document only to read doc.numPages -- never calls getPage/render for the gate.
3. Shows the composer chip as soon as the page-count gate passes (if it passes at all), BEFORE
   any thumbnail is ever rendered -- see test_chip_appears_before_thumbnail_renders below.
4. Renders the first-page thumbnail only AFTER that, reusing the same already-open document
   (never reopened a second time), destroying it once the thumbnail step is done either way.
5. Hard-caps the page-count open at PDF_PAGE_COUNT_TIMEOUT_MS (3s) -- a pathological PDF that
   hangs pdf.js's own parse lets the file through instead of hanging the attach forever, same as
   a parse failure.
pdf.js already runs its parse/render in a real Worker (confirmed via a window.Worker spy during
this investigation -- no main-thread "fake worker" fallback, no console warning), and
loadPdfJsLib's own pdfJsLibPromise memoization already made the library load lazy-once; neither
needed a change.

Limit enforcement itself is unchanged: an over-size/over-page PDF is still rejected before it
ever attaches, with the same #fileLimitNotice -- see test_over_limit_still_rejected below, and
test_chat_file_limit_notice.py (unmodified, still green against this change).

This test drives the real chat.html entirely offline: a background static file server (no
FastAPI/Supabase/model calls), real pdf.js (vendored under /vendor/pdfjs), and real PDFs built
on the fly with fitz (already a test-suite dependency -- see test_pdf_plan_size_limit.py).
Makes no real network or model call, needs no .env.

Run with: .venv/Scripts/python.exe test_chat_pdf_attach_speed.py
"""
import http.server
import io
import os
import random
import sys
import threading

import fitz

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


def build_realistic_pdf(num_pages: int) -> bytes:
    """A real PDF with real per-page image content (not just empty pages) -- close enough to a
    scanned textbook page that pdf.js's render/encode step has genuine work to do, unlike a bare
    PDF structure with no content streams at all."""
    try:
        from PIL import Image, ImageDraw, ImageFilter
    except ImportError:
        return build_minimal_pdf(num_pages)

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
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        page = doc.new_page(width=595, height=842)
        page.insert_image(rect, stream=buf.getvalue())
        page.insert_text((40, 40), f"page {i + 1}/{num_pages}", fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


def build_minimal_pdf(num_pages: int) -> bytes:
    """A syntactically valid, minimal N-page PDF (correct xref table, no content streams) --
    enough for pdf.js's page-count/open path, with nothing for it to render."""
    kids = " ".join(f"{3 + i} 0 R" for i in range(num_pages))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {num_pages} >>".encode(),
    ] + [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>" for _ in range(num_pages)]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_offset = len(out)
    n = len(objects) + 1
    out += f"xref\n0 {n}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {n} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF".encode()
    return bytes(out)


def install_blank_fetch_mock(page):
    page.evaluate("""() => {
        window.__chatCallCount = 0;
        window.fetch = async (url) => { if (String(url).endsWith('/chat')) window.__chatCallCount++;
            return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }); };
    }""")


def set_plan_limits(page, max_mb, max_pages):
    page.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": max_mb, "max_pages": max_pages})


def set_pdf_input_file(page, pdf_bytes, name="test.pdf"):
    page.set_input_files("#pdfInput", files=[{"name": name, "mimeType": "application/pdf", "buffer": pdf_bytes}])


def serve(directory, port):
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=directory, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


# Marks the instant addPdfFile itself starts, and the instant renderAttachmentPreview first shows
# a chip / shows one that's no longer .chat-pdf-chip-uploading -- all via performance.now() INSIDE
# the page, never the Python side's wall clock (confirmed, during this investigation, to be
# dominated by Playwright's own CDP file-transfer overhead for a multi-MB buffer -- a constant
# cost of the test apparatus itself, unrelated to chat.html, that swamps any real in-page
# difference). Also tracks whether a thumbnail had already arrived (selectedPDFThumbLocalUrl) by
# the time the chip first became ready, and counts dataUrlToBytes/File.arrayBuffer calls.
INSTRUMENT_JS = r"""
() => {
  window.__t = {};
  window.__arrayBufferCalls = 0;
  window.__dataUrlToBytesCalls = 0;
  const origArrayBuffer = File.prototype.arrayBuffer;
  File.prototype.arrayBuffer = function() { window.__arrayBufferCalls++; return origArrayBuffer.call(this); };
  if (typeof window.dataUrlToBytes === 'function') {
    const orig = window.dataUrlToBytes;
    window.dataUrlToBytes = function(u) { window.__dataUrlToBytesCalls++; return orig(u); };
  }
  const origAdd = window.addPdfFile;
  window.addPdfFile = async function() {
    window.__attachT0 = performance.now();
    return origAdd.apply(this, arguments);
  };
  const origRender = window.renderAttachmentPreview;
  window.renderAttachmentPreview = function() {
    const r = origRender.apply(this, arguments);
    if (window.__attachT0 != null) {
      const chip = document.querySelector('.chat-pdf-chip');
      if (chip && window.__t.toFirstPaintMs === undefined) {
        window.__t.toFirstPaintMs = performance.now() - window.__attachT0;
        window.__t.thumbAlreadyPresentAtFirstPaint = !!window.selectedPDFThumbLocalUrl;
      }
      if (chip && !chip.classList.contains('chat-pdf-chip-uploading') && window.__t.toReadyMs === undefined) {
        window.__t.toReadyMs = performance.now() - window.__attachT0;
      }
    }
    return r;
  };
}
"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 23000
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(color_scheme="dark").new_page()

            print("\n# A real 12-page PDF with real per-page image content: generous timing bound, chip appears before its thumbnail renders")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=10, max_pages=100)
            page.evaluate(INSTRUMENT_JS)
            realistic_pdf = build_realistic_pdf(12)
            set_pdf_input_file(page, realistic_pdf, "realistic.pdf")
            # Generous on purpose (not a tight perf assertion that would flake on a loaded CI
            # box) -- this is a regression guard against the chip taking SECONDS, as ca472b0 did
            # for a dense real PDF, not a benchmark.
            page.wait_for_function("window.__t && window.__t.toReadyMs !== undefined", timeout=5000)
            timings = page.evaluate("window.__t")
            pages = page.evaluate("selectedPDFPages")
            array_buffer_calls = page.evaluate("window.__arrayBufferCalls")
            data_url_to_bytes_calls = page.evaluate("window.__dataUrlToBytesCalls")
            check(f"chip becomes ready well under the generous 5s bound (actual: {timings.get('toReadyMs'):.0f} ms)",
                  timings.get("toReadyMs", 1e9) < 5000, timings)
            check("real page count (12) is read before the chip appears", pages == 12, pages)
            check("the thumbnail has NOT rendered yet at the moment the chip first appears (deferred, not blocking)",
                  timings.get("thumbAlreadyPresentAtFirstPaint") is False, timings)
            check("file bytes are read exactly once (file.arrayBuffer called once, no second FileReader pass over the whole PDF)",
                  array_buffer_calls == 1, array_buffer_calls)
            check("the old base64-decode-loop path (dataUrlToBytes) is never used for this attach at all",
                  data_url_to_bytes_calls == 0, data_url_to_bytes_calls)
            # The thumbnail does arrive eventually, in the background, after the chip was already ready.
            page.wait_for_function("!!selectedPDFThumbLocalUrl", timeout=5000)
            check("the thumbnail still arrives afterward (progressive, not dropped)", True)

            print("\n# A PDF whose page-count open never resolves: the 3s timeout lets the file through")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=10, max_pages=1)  # a cap of 1 page -- would reject a real multi-page file if the count were ever known
            page.evaluate("""() => {
                window.loadPdfJsLib = async function() {
                    return { getDocument: function() { return { promise: new Promise(function() {}) }; } };
                };
            }""")
            set_pdf_input_file(page, build_minimal_pdf(5), "hangs.pdf")
            # Real ~3s wait (PDF_PAGE_COUNT_TIMEOUT_MS is a chat.html-internal const, not meant
            # to be overridden from outside) -- bounded, and only this one test pays it.
            page.wait_for_selector(".chat-pdf-chip", timeout=5000)
            check("the file still attaches once the page-count open times out", bool(page.evaluate("!!selectedPDF")))
            check("no rejection notice appears for a timed-out, unknown page count", not bool(page.evaluate("!!document.getElementById('fileLimitNotice')")))
            check("page count is left unknown, never guessed", page.evaluate("selectedPDFPages") is None)

            print("\n# A PDF whose page-count open rejects outright: same fallthrough as the timeout, no need to wait")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=10, max_pages=1)
            page.evaluate("""() => {
                window.loadPdfJsLib = async function() {
                    return { getDocument: function() { return { promise: Promise.reject(new Error('corrupt')) }; } };
                };
            }""")
            set_pdf_input_file(page, build_minimal_pdf(5), "corrupt.pdf")
            page.wait_for_selector(".chat-pdf-chip", timeout=5000)
            check("the file still attaches when pdf.js's own open rejects", bool(page.evaluate("!!selectedPDF")))
            check("no rejection notice appears for an open failure", not bool(page.evaluate("!!document.getElementById('fileLimitNotice')")))

            print("\n# Limit enforcement itself is unchanged: an over-page PDF is still rejected before it ever attaches")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=10, max_pages=5)
            set_pdf_input_file(page, build_minimal_pdf(8), "overpages.pdf")
            page.wait_for_selector("#fileLimitNotice", timeout=5000)
            check("the over-page file never attaches", page.evaluate("selectedPDF") is None)
            check("no /chat call is ever made for a rejected attach-only attempt", page.evaluate("window.__chatCallCount") == 0)

            print("\n# Limit enforcement: an over-size PDF is still rejected before it ever attaches")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=3, max_pages=100)
            padded = build_minimal_pdf(1) + b"\n%" + b"0" * (4 * 1024 * 1024) + b"\n"
            set_pdf_input_file(page, padded, "oversize.pdf")
            page.wait_for_selector("#fileLimitNotice", timeout=5000)
            check("the oversized file never attaches", page.evaluate("selectedPDF") is None)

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
