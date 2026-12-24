"""Regression test for chat.html's attach-time PDF file-limit UX.

Bug report: attaching an oversized/over-page-count PDF sent it to /chat anyway, the server
returned 413, and chat.html showed a red serif fake assistant message (showErrorBubble's own
.error-text, which inherits the serif Chat Font setting since it's rendered as a real answer
bubble) with a retry icon and the file card left sitting in the chat. The fix (see chat.html's
addPdfFile, showFileLimitNotice, pdfLimitNoticeLine, revertOptimisticUserMessage):

1. addPdfFile now checks the attached file against the student's own plan limits (pdfLimits --
   real numbers from server.py's PDF_LIMITS, fetched by refreshUsageBanner, never hardcoded)
   BEFORE it ever joins the composer: size synchronously, page count via pdf.js (extractPdfPreview,
   already loaded for the thumbnail -- no new dependency). An over-limit file never attaches at
   all and never gets sent -- see test_over_size_rejected_before_attach/test_over_page_rejected_
   before_attach below.
2. The rejection shows as a small #fileLimitNotice banner directly above the composer (UI font,
   muted red, close button, auto-dismiss), never the old attach-with-error-card-blocking-Send
   behavior, and never a chat message.
3. A page count that can't be read client-side (preview === null -- see extractPdfPreview's own
   comment) is deliberately let through: the file attaches normally and the server decides --
   see test_unreadable_page_count_falls_through_to_attach below. (This also means the old
   client-side "pdfUnreadable blocks Send" behavior is gone: fitz, the server's own parser, may
   still open a file pdf.js's vendored build can't.)
4. A mixed pick (an over-limit PDF alongside a valid image) still attaches the valid one -- see
   test_mixed_selection_keeps_valid_file below.
5. The server's own 413 fallback for this same shape (test_chat_413_error_handling.py's plan_limit_*
   cases) is covered there, not duplicated here.

This test drives the real chat.html entirely offline: a background static file server (no
FastAPI/Supabase/model calls), real pdf.js (vendored under /vendor/pdfjs, loaded by the page
itself) parsing a real minimal PDF built on the fly, and window.pdfLimits set directly (standing
in for refreshUsageBanner's own network fetch). Makes no real network or model call, needs no .env.

Run with: .venv/Scripts/python.exe test_chat_file_limit_notice.py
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


def build_minimal_pdf(num_pages: int) -> bytes:
    """A syntactically valid, minimal N-page PDF (correct xref table, no content streams --
    pages don't need any to be valid) -- small and fast enough to build inline for a test, real
    enough for pdf.js's normal (non-recovery) parse path to report exactly num_pages pages."""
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
    """No real /chat call is expected in most of these tests (the rejection happens client-side,
    before any send) -- this just stands in for every network call the page makes on load
    (sidebar save, usage banner, etc.) so nothing hangs waiting on a real one. Tests that DO
    expect a /chat call override window.fetch again afterward."""
    page.evaluate("""() => {
        window.__chatCallCount = 0;
        window.fetch = async (url, opts) => {
            if (String(url).endsWith('/chat')) window.__chatCallCount++;
            return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
        };
    }""")


def set_plan_limits(page, max_mb, max_pages):
    page.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": max_mb, "max_pages": max_pages})


def set_pdf_input_file(page, pdf_bytes, name="test.pdf"):
    page.set_input_files("#pdfInput", files=[{"name": name, "mimeType": "application/pdf", "buffer": pdf_bytes}])


def jpeg_bytes():
    # 1x1 JPEG, just enough for the image attach path's own type check to accept it.
    import base64
    return base64.b64decode(
        "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRE"
        "NDg8QEBEQCgwSExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkLEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQ"
        "EBAQEBAQEBAQEBAQEBD/wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/xAAUEAEAAAAAAAAAAAAA"
        "AAAAAAAA/8QAFQEBAQAAAAAAAAAAAAAAAAAAAAX/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCdABmX/9k="
    )


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 22000
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(color_scheme="dark").new_page()

            print("\n# A 2-page PDF under the free plan's 3MB/5-page limits attaches normally")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=3, max_pages=5)
            set_pdf_input_file(page, build_minimal_pdf(2), "valid.pdf")
            page.wait_for_function("!!selectedPDF && selectedPDFPages === 2", timeout=5000)
            check("the valid PDF attaches (selectedPDF set)", page.evaluate("!!selectedPDF"))
            check("its real page count (2) is read and stored", page.evaluate("selectedPDFPages") == 2)
            check("no rejection notice appears for a valid file", page.evaluate("!document.getElementById('fileLimitNotice')"))

            print("\n# An over-SIZE PDF (under the free plan's 3MB cap) never attaches -- rejected before it joins the composer")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=3, max_pages=5)
            # A 1-page PDF, but padded well past 3MB in a harmless comment inside the file --
            # addPdfFile's size check runs on file.size alone, before the file is even parsed, so
            # the padding's content doesn't matter, only its byte count.
            padded = build_minimal_pdf(1) + b"\n%" + b"0" * (4 * 1024 * 1024) + b"\n"
            set_pdf_input_file(page, padded, "oversize.pdf")
            page.wait_for_selector("#fileLimitNotice", timeout=5000)
            notice = page.evaluate("document.getElementById('fileLimitNotice').textContent")
            check("the oversized file never attaches (selectedPDF stays null)", page.evaluate("selectedPDF") is None)
            check("the size-limit notice names the real 3MB cap", "3" in notice, notice)
            check("the notice never names the page cap (size was the only thing wrong)", "5" not in notice.replace("3", ""), notice)
            check("no attachment card/chip was ever rendered", page.evaluate("document.querySelectorAll('.chat-pdf-chip').length") == 0)

            print("\n# An over-PAGE-COUNT PDF (under the free plan's 5-page cap) never attaches -- rejected before it joins the composer")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=3, max_pages=5)
            set_pdf_input_file(page, build_minimal_pdf(8), "overpages.pdf")
            page.wait_for_selector("#fileLimitNotice", timeout=5000)
            notice = page.evaluate("document.getElementById('fileLimitNotice').textContent")
            check("the over-page file never attaches (selectedPDF stays null)", page.evaluate("selectedPDF") is None)
            check("the page-limit notice names the real 5-page cap", "5" in notice, notice)
            check("the notice never names the size cap (pages was the only thing wrong)", "3" not in notice, notice)
            check("no attachment card/chip was ever rendered", page.evaluate("document.querySelectorAll('.chat-pdf-chip').length") == 0)
            check("sendMessage never fires a /chat call for a rejected attach-only attempt",
                  page.evaluate("window.__chatCallCount") == 0)

            print("\n# A PDF pdf.js can't open at all (page count unreadable) falls through and still attaches -- the server decides")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=3, max_pages=5)
            set_pdf_input_file(page, b"%PDF-1.4\nnot a real pdf body, pdf.js can't open this\n%%EOF", "garbled.pdf")
            page.wait_for_function("selectedPDFStatus !== null", timeout=5000)
            check("the file still attaches despite an unreadable page count", page.evaluate("!!selectedPDF"))
            check("no rejection notice appears for this -- the client never blocks on an unknown page count",
                  page.evaluate("!document.getElementById('fileLimitNotice')"))
            check("page count is left unknown rather than guessed", page.evaluate("selectedPDFPages") is None)

            print("\n# Mixed selection (one over-page PDF + one valid image dropped together): the image still attaches, the PDF is rejected")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            install_blank_fetch_mock(page)
            set_plan_limits(page, max_mb=3, max_pages=5)
            import base64
            page.evaluate(
                """([pdfB64, imgB64]) => {
                    function toFile(b64, name, type) {
                        const bin = atob(b64);
                        const bytes = new Uint8Array(bin.length);
                        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
                        return new File([bytes], name, { type });
                    }
                    const pdf = toFile(pdfB64, 'overpages.pdf', 'application/pdf');
                    const img = toFile(imgB64, 'photo.jpg', 'image/jpeg');
                    addPdfFile(pdf);
                    addImageFiles([img]);
                }""",
                [base64.b64encode(build_minimal_pdf(8)).decode(), base64.b64encode(jpeg_bytes()).decode()],
            )
            page.wait_for_function("selectedImages.length === 1", timeout=5000)
            page.wait_for_selector("#fileLimitNotice", timeout=5000)
            check("the valid image still attaches", page.evaluate("selectedImages.length") == 1)
            check("the over-page PDF is rejected, not attached", page.evaluate("selectedPDF") is None)
            check("the rejection notice still appears for the PDF", bool(page.evaluate("document.getElementById('fileLimitNotice')")))

            print("\n# The notice's strings exist in both EN and HI, and actually change with the language")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof t === 'function'", timeout=15000)
            page.evaluate("() => localStorage.setItem('neet_lang', 'en')")
            en_size = page.evaluate("t('chat', 'fileLimitNoticeSize')")
            en_pages = page.evaluate("t('chat', 'fileLimitNoticePages')")
            en_both = page.evaluate("t('chat', 'fileLimitNoticeBoth')")
            page.evaluate("() => localStorage.setItem('neet_lang', 'hi')")
            hi_size = page.evaluate("t('chat', 'fileLimitNoticeSize')")
            hi_pages = page.evaluate("t('chat', 'fileLimitNoticePages')")
            hi_both = page.evaluate("t('chat', 'fileLimitNoticeBoth')")
            check("EN size-limit string exists and names the {size} slot", bool(en_size) and "{size}" in en_size, en_size)
            check("EN page-limit string exists and names the {pages} slot", bool(en_pages) and "{pages}" in en_pages, en_pages)
            check("EN both-limits string exists and names both slots", bool(en_both) and "{size}" in en_both and "{pages}" in en_both, en_both)
            check("HI size-limit string exists and differs from EN", bool(hi_size) and hi_size != en_size, hi_size)
            check("HI page-limit string exists and differs from EN", bool(hi_pages) and hi_pages != en_pages, hi_pages)
            check("HI both-limits string exists and differs from EN", bool(hi_both) and hi_both != en_both, hi_both)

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
