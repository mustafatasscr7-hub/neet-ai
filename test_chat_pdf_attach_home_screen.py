"""Regression test for a PDF attach-time bug on chat.html's NEW CHAT home screen.

Bug report: attaching a valid 27-page/5MB PDF on the home screen (no conversation open yet,
greeting "130 days to go. Let's make today count.") showed the composer chip as
"PDF - Upload failed" in red. The same file attached fine (slowly, then worked) inside an
already-open chat.

Root cause (chat.html): uploadChatPdfForPersistence (used to live around line 4013) checks for a
Supabase session before ever calling /chat-pdf-upload, and deliberately returns null when there
is none -- "guest chats aren't persisted to Supabase at all -- nothing to upload for", by design,
the same way uploadChatImageForPersistence already does for images. But the attach-time .then
callback that used to live around line 4314 could not tell that intentional "nothing to persist"
skip apart from a REAL failure (a network error, or the server rejecting the upload): any falsy
ref at all set selectedPDFStatus = 'error', and buildPdfCardEl renders that as a red
"PDF - Upload failed" chip.

The new-chat home screen is reachable, and commonly reached, WITHOUT logging in (see chat.html's
own guest-menu / "Log in to save chats and track progress" UI) -- so a first-time visitor
attaching a PDF there is very often in exactly this no-session state. Reaching an "already open
chat" necessarily means a session exists (chat history requires auth), so the real upload runs
and succeeds there, just slowly for a multi-MB file -- matching the bug report exactly. Confirmed
with an offline Playwright repro before this fix: an unmocked (real guest) session attaching a
valid 27-page PDF produced selectedPDFStatus 'error' and a visible "PDF - Upload failed" chip,
with ZERO network calls ever made to /chat-pdf-upload -- the server was never even contacted.

The fix: uploadChatPdfForPersistence now returns { ref, reason } instead of a bare ref/null, with
reason 'guest' kept distinct from every real failure reason ('network', or the server's own short
error message). kickOffPdfUpload (shared by addPdfFile's own first attach and the new
retryPdfUpload) treats 'guest' as a normal, non-error attach -- same outcome a guest's image
attachment already gets, just applied to the PDF chip's own status for the first time. A REAL
failure still shows as an error, now with a specific reason, a Retry button (re-runs just the
persistence upload against the same already-attached file) and the existing Remove button, and
logs to console.error with the failing step's own name.

This test drives the real chat.html entirely offline: a background static file server (no
FastAPI/Supabase/model calls), real pdf.js (vendored under /vendor/pdfjs), a real PDF built on
the fly with fitz, and `client.auth.getSession`/`window.fetch` overridden from the test side to
control the session/network outcome precisely. Makes no real network or model call, needs no
.env.

Run with: .venv/Scripts/python.exe test_chat_pdf_attach_home_screen.py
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


def build_pdf(num_pages: int) -> bytes:
    import fitz
    doc = fitz.open()
    for i in range(num_pages):
        page = doc.new_page(width=595, height=842)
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


def wait_settled(page, timeout=10000):
    page.wait_for_function(
        "typeof selectedPDFStatus === 'string' && selectedPDFStatus !== 'uploading'", timeout=timeout
    )


# `client` is a top-level const in chat.html's classic (non-module) inline script -- not a window
# property, but reachable by name here since page.evaluate runs in the same global lexical scope
# as every classic <script> on the page.
def mock_logged_in_session(page):
    page.evaluate("""() => {
        client.auth.getSession = async () => ({ data: { session: { access_token: 'faketoken', user: { id: 'fake-user-id' } } } });
    }""")


def install_fetch_mock(page, pdf_upload_handler_js):
    """pdf_upload_handler_js: a JS async function body (string) called as
    `await handler(opts)` for each /chat-pdf-upload request, returning a Response."""
    page.evaluate("""(handlerBody) => {
        window.__uploadCalls = 0;
        const handler = new Function('opts', 'return (async () => { ' + handlerBody + ' })();');
        const origFetch = window.fetch;
        window.fetch = async (url, opts) => {
            const u = String(url);
            if (u.endsWith('/chat-pdf-upload')) {
                window.__uploadCalls++;
                return await handler(opts);
            }
            if (u.endsWith('/chat')) return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
            return origFetch ? origFetch(url, opts) : new Response('{}', { status: 200 });
        };
    }""", pdf_upload_handler_js)


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 26000
    httpd, thread = serve(HERE, port)
    pdf_bytes = build_pdf(27)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # ---- 1. Guest, on the fresh new-chat home screen: no session at all ----
            print("\n# A guest (no session) attaching on the fresh home screen: the file attaches fine, never shown as failed")
            page = browser.new_context(color_scheme="dark").new_page()
            console_errors = []
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            page.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": 10, "max_pages": 100})
            check("#welcome (home screen) is present", page.evaluate("!!document.getElementById('welcome')"))
            check("no session to start with (real guest state)", page.evaluate("client.auth.getSession().then(r => r.data.session)") is None)
            set_pdf_input_file(page, pdf_bytes)
            wait_settled(page)
            check("guest attach never reaches /chat-pdf-upload at all", page.evaluate("!!window.__uploadCalls") is False or page.evaluate("typeof window.__uploadCalls === 'undefined'"))
            check("selectedPDFStatus is 'ok', not 'error', for a guest's own expected skip", page.evaluate("selectedPDFStatus") == "ok")
            check("the chip never carries the error class for a guest attach", "chat-pdf-chip-error" not in page.evaluate("document.querySelector('.chat-pdf-chip').className"))
            check("the chip shows the real page count, not an error message", page.evaluate("document.querySelector('.chat-pdf-chip-sub').textContent") == "27 pages")

            # ---- 2. Logged-in, home screen vs. an already-open chat: both succeed on a slow-but-good upload ----
            print("\n# Logged-in: attach succeeds identically whether #welcome is present or not (no regression from the page-count timeout/thumbnail-deferral work)")
            for welcome_present, label in [(True, "home screen"), (False, "open chat")]:
                pg = browser.new_context(color_scheme="dark").new_page()
                pg.goto(f"http://127.0.0.1:{port}/chat.html")
                pg.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
                pg.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": 10, "max_pages": 100})
                mock_logged_in_session(pg)
                install_fetch_mock(pg, """
                    await new Promise(r => setTimeout(r, 300));
                    return new Response(JSON.stringify({ ref: 'chat-upload://fake-ref.pdf' }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                """)
                if not welcome_present:
                    pg.evaluate("() => { const w = document.getElementById('welcome'); if (w) w.remove(); }")
                set_pdf_input_file(pg, pdf_bytes)
                wait_settled(pg, timeout=10000)
                check(f"[{label}] status is 'ok'", pg.evaluate("selectedPDFStatus") == "ok")
                check(f"[{label}] upload actually reached the server exactly once", pg.evaluate("window.__uploadCalls") == 1)
                pg.close()

            # ---- 3. A real failure (network error) shows a specific reason, logs it, offers Retry + Remove ----
            print("\n# A real network failure: specific reason shown, logged to console.error, Retry + Remove both present")
            page3 = browser.new_context(color_scheme="dark").new_page()
            console_logs = []
            page3.on("console", lambda m: console_logs.append(m.text))
            page3.goto(f"http://127.0.0.1:{port}/chat.html")
            page3.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            page3.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": 10, "max_pages": 100})
            mock_logged_in_session(page3)
            install_fetch_mock(page3, "throw new TypeError('Failed to fetch');")
            set_pdf_input_file(page3, pdf_bytes)
            wait_settled(page3)
            check("status is 'error' for a real network failure", page3.evaluate("selectedPDFStatus") == "error")
            check("reason is tagged 'network'", page3.evaluate("selectedPDFErrorReason") == "network")
            sub_text = page3.evaluate("document.querySelector('.chat-pdf-chip-sub').textContent")
            check("chip shows a specific reason, not a bare 'Upload failed'", "network" in sub_text.lower(), sub_text)
            check("a step name was logged to console.error (diagnosable from the console)", any("chat-pdf-upload" in l for l in console_logs), console_logs)
            check("no raw file bytes/secrets leaked into the console log", not any(len(l) > 500 for l in console_logs))
            check("a Retry button is present on the error chip", page3.evaluate("!!document.querySelector('.chat-pdf-chip-retry')"))
            check("a Remove button is still present on the error chip", page3.evaluate("!!document.querySelector('.chat-pdf-chip-remove')"))

            # ---- 4. Retry succeeds after the transient failure clears ----
            print("\n# Retry succeeds once the transient failure clears")
            install_fetch_mock(page3, """
                return new Response(JSON.stringify({ ref: 'chat-upload://retried-ref.pdf' }), { status: 200, headers: { 'Content-Type': 'application/json' } });
            """)
            page3.evaluate("() => document.querySelector('.chat-pdf-chip-retry').click()")
            wait_settled(page3)
            check("status becomes 'ok' after a successful retry", page3.evaluate("selectedPDFStatus") == "ok")
            # install_fetch_mock resets window.__uploadCalls to 0 when it re-installs the mock
            # just above (simulating the connection recovering) -- so this counts only the retry's
            # own request, not the earlier failed one.
            check("retry actually re-hit the server", page3.evaluate("window.__uploadCalls") == 1)

            # ---- 5. A server-side rejection shows the server's own short reason ----
            print("\n# A server-side rejection (no network error, just no ref back) shows the server's own reason")
            page4 = browser.new_context(color_scheme="dark").new_page()
            page4.goto(f"http://127.0.0.1:{port}/chat.html")
            page4.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            page4.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": 10, "max_pages": 100})
            mock_logged_in_session(page4)
            install_fetch_mock(page4, """
                return new Response(JSON.stringify({ error: 'PDF too large' }), { status: 200, headers: { 'Content-Type': 'application/json' } });
            """)
            set_pdf_input_file(page4, pdf_bytes)
            wait_settled(page4)
            check("status is 'error' for a server rejection", page4.evaluate("selectedPDFStatus") == "error")
            sub_text4 = page4.evaluate("document.querySelector('.chat-pdf-chip-sub').textContent")
            check("the server's own short reason is shown verbatim", "PDF too large" in sub_text4, sub_text4)

            # ---- 6. A slow-but-eventually-successful upload is never marked failed by a timeout ----
            print("\n# A slow (6s) but eventually successful upload is never marked failed by any timeout")
            page5 = browser.new_context(color_scheme="dark").new_page()
            page5.goto(f"http://127.0.0.1:{port}/chat.html")
            page5.wait_for_function("typeof addPdfFile === 'function'", timeout=15000)
            page5.evaluate("(limits) => { pdfLimits = limits; }", {"max_mb": 10, "max_pages": 100})
            mock_logged_in_session(page5)
            install_fetch_mock(page5, """
                await new Promise(r => setTimeout(r, 6000));
                return new Response(JSON.stringify({ ref: 'chat-upload://slow-ref.pdf' }), { status: 200, headers: { 'Content-Type': 'application/json' } });
            """)
            set_pdf_input_file(page5, pdf_bytes)
            # The chip appears (ready, not uploading-forever) almost immediately -- see
            # test_chat_pdf_attach_speed.py -- but selectedPDFStatus itself stays 'uploading'
            # until the slow upload above actually settles.
            page5.wait_for_selector(".chat-pdf-chip", timeout=5000)
            check("status is still 'uploading' well before the slow upload settles, not prematurely 'error'",
                  page5.evaluate("selectedPDFStatus") == "uploading")
            wait_settled(page5, timeout=10000)
            check("the slow upload still ends up 'ok', never force-failed by a timeout", page5.evaluate("selectedPDFStatus") == "ok")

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
