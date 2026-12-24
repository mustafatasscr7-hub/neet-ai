"""Regression test for the chat.html side of the /chat 413 fix.

Bug report: attaching a 5MB PDF made /chat return 413, and chat.html showed a permanent loader
with no message; clicking Retry stacked another spinner on top instead of replacing it. Root
causes found and fixed:

1. The 413 branch only ever recognized the PDF-plan-limit shape (detail.max_chars / detail.max_mb
   + detail.max_pages). A bare-string detail (the raw request-body-cap 413, now fixed server-side
   to be an object too -- see test_chat_body_size_limit.py) or an "unreadable PDF" detail (no
   max_pages) fell through to the PDF-limit branch and rendered a garbled "This PDF exceeds your
   plan's limit ( MB /  pages)." instead of a real message.
2. performAnswerRetry's `await getResendAttachments(userMsg)` runs before streamAIResponse ever
   sets isStreaming -- even for a plain text retry with nothing to resend, getResendAttachments is
   still an `async function`, so this is a real (if short) window, not just a network-bound edge
   case. A second Retry click landing in that window bypassed the `if (isStreaming) return` guard
   and appended a second .inline-regen-spinner onto the same bubble. Fixed with a synchronous
   retryInProgress flag set the instant retryMessage/retryUserMessage are entered.

Updated for the later "file limit errors behave like Claude's own chat" change (see
test_chat_file_limit_notice.py for the attach-time half): the PDF-plan-limit 413 shape
(detail.max_pages present) is no longer one of showErrorBubble's cases at all -- a rejected PDF
must never look like a failed message. It now undoes the optimistic user row sendMessage already
added, restores the typed text, and shows the small #fileLimitNotice banner instead -- see
run_plan_limit_413_case below, which replaces the old run_single_413_case assertions for this
shape. The other three 413 shapes (doubt-too-long, unreadable, request_too_large) are unchanged.

This test drives the real chat.html entirely offline: a background static file server (no
FastAPI/Supabase/model calls) plus an in-page fetch mock that returns controlled /chat responses.
Makes no real network or model call, needs no .env.

Run with: .venv/Scripts/python.exe test_chat_413_error_handling.py
"""
import http.server
import json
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


def install_fetch_mock(page, chat_response_js):
    """chat_response_js: a JS expression (string) for a function (url, opts) -> Response | Promise
    used for the one-shot /chat response. Every other URL gets a bland 200 '{}' so nothing hangs
    waiting on a real network call (sidebar save, usage banner, etc.)."""
    page.evaluate(
        """(chatResponseFactorySrc) => {
            window.__fetchCalls = [];
            const chatResponseFactory = eval('(' + chatResponseFactorySrc + ')');
            window.fetch = async (url, opts) => {
                const u = String(url);
                window.__fetchCalls.push({ url: u, t: performance.now() });
                if (u.endsWith('/chat')) {
                    return chatResponseFactory(u, opts);
                }
                return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
            };
        }""",
        chat_response_js,
    )


def send_plain_text(page, text):
    page.evaluate(
        """(text) => {
            const el = document.getElementById('userInput');
            el.value = text;
            el.dispatchEvent(new Event('input'));
            sendMessage();
        }""",
        text,
    )


def get_last_error_text():
    return "document.querySelector('.bubble-text.error-text')"


def run_single_413_case(page, port, detail_obj, expected_substring, case_label):
    page.goto(f"http://127.0.0.1:{port}/chat.html")
    page.wait_for_function("typeof sendMessage === 'function'", timeout=15000)
    install_fetch_mock(page, """(url, opts) => new Response(JSON.stringify({detail: %s}),
        { status: 413, headers: { 'Content-Type': 'application/json' } })""" % json.dumps(detail_obj))

    send_plain_text(page, f"doubt text for {case_label}")

    # Loader must come down -- no permanent spinner.
    page.wait_for_function(
        "document.querySelectorAll('.typing-row').length === 0 && "
        "document.querySelectorAll('.inline-regen-spinner').length === 0",
        timeout=5000,
    )
    err_text = page.evaluate(f"{get_last_error_text()}?.textContent || null")
    retry_btn = page.evaluate("!!document.querySelector('.action-btn[title=\"Retry\"]')")
    return err_text, retry_btn


def run_plan_limit_413_case(page, port, detail_obj, case_label):
    """The PDF-plan-limit 413 shape (detail.max_pages present) -- never showErrorBubble, never a
    retry icon: the optimistic user row sendMessage added before the request even went out is
    undone, the typed text goes back into the input box, and the #fileLimitNotice banner shows
    instead. Returns (notice_text, error_text, retry_btn, user_row_count, restored_input_value)."""
    page.goto(f"http://127.0.0.1:{port}/chat.html")
    page.wait_for_function("typeof sendMessage === 'function'", timeout=15000)
    install_fetch_mock(page, """(url, opts) => new Response(JSON.stringify({detail: %s}),
        { status: 413, headers: { 'Content-Type': 'application/json' } })""" % json.dumps(detail_obj))

    typed_text = f"doubt text for {case_label}"
    send_plain_text(page, typed_text)

    page.wait_for_function(
        "document.querySelectorAll('.typing-row').length === 0 && "
        "document.querySelectorAll('.inline-regen-spinner').length === 0",
        timeout=5000,
    )
    notice_text = page.evaluate("document.getElementById('fileLimitNotice')?.textContent || null")
    error_text = page.evaluate(f"{get_last_error_text()}?.textContent || null")
    retry_btn = page.evaluate("!!document.querySelector('.action-btn[title=\"Retry\"]')")
    user_row_count = page.evaluate("document.querySelectorAll('.message-row.user').length")
    restored_value = page.evaluate("document.getElementById('userInput').value")
    return notice_text, error_text, retry_btn, user_row_count, restored_value


def run_bare_string_413_case(page, port):
    """The raw body-size-cap 413 used to be a bare string detail -- confirms chat.html survives
    that shape gracefully too (falls back to the generic error, never throws/hangs) even though
    server.py no longer sends it that way, as defense in depth for any other 413 source."""
    page.goto(f"http://127.0.0.1:{port}/chat.html")
    page.wait_for_function("typeof sendMessage === 'function'", timeout=15000)
    install_fetch_mock(page, """(url, opts) => new Response(JSON.stringify({detail: "Request body too large (max 28 MB)."}),
        { status: 413, headers: { 'Content-Type': 'application/json' } })""")
    send_plain_text(page, "doubt text for bare-string 413")
    page.wait_for_function(
        "document.querySelectorAll('.typing-row').length === 0 && "
        "document.querySelectorAll('.inline-regen-spinner').length === 0",
        timeout=5000,
    )
    err_text = page.evaluate(f"{get_last_error_text()}?.textContent || null")
    return err_text


def run_generic_error_case(page, port, status, case_label):
    page.goto(f"http://127.0.0.1:{port}/chat.html")
    page.wait_for_function("typeof sendMessage === 'function'", timeout=15000)
    install_fetch_mock(page, """(url, opts) => new Response('', { status: %d })""" % status)
    send_plain_text(page, f"doubt text for {case_label}")
    page.wait_for_function(
        "document.querySelectorAll('.typing-row').length === 0",
        timeout=5000,
    )
    err_text = page.evaluate(f"{get_last_error_text()}?.textContent || null")
    retry_btn = page.evaluate("!!document.querySelector('.action-btn[title=\"Retry\"]')")
    return err_text, retry_btn


def run_double_click_retry_case(page, port, button_selector='.message-row.ai .action-btn[title="Retry"]'):
    page.goto(f"http://127.0.0.1:{port}/chat.html")
    page.wait_for_function("typeof sendMessage === 'function'", timeout=15000)

    # First attempt fails (500) so a Retry-only row is created; subsequent /chat calls (the
    # retries) succeed with a short streamed answer, after a small delay so a synchronous
    # double-click's race window is exercised even generously.
    install_fetch_mock(page, """(url, opts) => {
        window.__chatCallCount = (window.__chatCallCount || 0) + 1;
        if (window.__chatCallCount === 1) {
            return new Response('', { status: 500 });
        }
        const stream = new ReadableStream({
            async start(controller) {
                await new Promise(r => setTimeout(r, 80));
                controller.enqueue(new TextEncoder().encode('Chapter: Test\\n\\nAnswer:\\n- retried ok'));
                controller.close();
            }
        });
        return new Response(stream, { status: 200 });
    }""")

    send_plain_text(page, "doubt text for double-click retry")
    page.wait_for_selector(button_selector, timeout=5000)

    # Fire two rapid clicks on the real DOM retry button, exactly as a real double-click would --
    # not two awaited calls, so the second lands while the first's getResendAttachments() await is
    # still pending (the actual race this bug lived in). retryInProgress is set synchronously in
    # that same first click, before either await -- so the second click's guard check (which runs
    # synchronously too, immediately after the first click returns) already sees it and bails out
    # before ever reaching performAnswerRetry a second time.
    page.evaluate(
        """(sel) => {
            const btn = document.querySelector(sel);
            btn.click();
            btn.click();
        }""",
        button_selector,
    )

    # The spinner itself only appears once streamAIResponse is actually entered (after
    # getResendAttachments resolves), a tick or two after the clicks above -- wait for it, then
    # confirm there was never more than one, for the full lifetime of this regenerate.
    page.wait_for_selector('.inline-regen-spinner', timeout=5000)
    spinner_count_once_visible = page.evaluate("document.querySelectorAll('.inline-regen-spinner').length")

    page.wait_for_function(
        "document.querySelector('.bubble-text') && "
        "document.querySelector('.bubble-text').textContent.includes('retried ok')",
        timeout=5000,
    )
    spinner_count_after_done = page.evaluate("document.querySelectorAll('.inline-regen-spinner').length")
    final_chat_call_count = page.evaluate("window.__chatCallCount")
    return spinner_count_once_visible, spinner_count_after_done, final_chat_call_count


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 21000
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(color_scheme="dark").new_page()

            print("\n# 413: raw body-size cap (request_too_large) -> clear 'file too large' message with the real N")
            err, retry_btn = run_single_413_case(
                page, port,
                {"message": "Request body too large (max 28 MB).", "max_mb": 28, "max_file_mb": 21, "request_too_large": True},
                "21", "request_too_large",
            )
            check("loader is gone and a real error message is shown (not stuck forever)", bool(err), err)
            check("message names the real file-size limit (21), not blank/garbled", err and "21" in err, err)
            check("retry icon is kept", retry_btn)

            print("\n# 413: unreadable/corrupted PDF -> the server's real message is shown verbatim, not the PDF-limit template")
            err, retry_btn = run_single_413_case(
                page, port,
                {"message": "This PDF could not be read. It may be corrupted or password-protected.", "unreadable": True},
                None, "unreadable",
            )
            check("the real unreadable-PDF message is shown", err == "This PDF could not be read. It may be corrupted or password-protected.", err)
            check("never shows the garbled PDF-limit template (blank MB/pages)", err and "exceeds your plan" not in err, err)
            check("retry icon is kept", retry_btn)

            print("\n# 413: PDF exceeds BOTH the size and page caps -> notice names both numbers, no assistant message")
            notice, err, retry_btn, user_rows, restored = run_plan_limit_413_case(
                page, port,
                {"message": "x", "max_mb": 3, "max_pages": 5, "size_mb": 5.0, "pages": 7, "tier": "free", "next_tier": "Pro",
                 "exceeds_size": True, "exceeds_pages": True},
                "plan_limit_both",
            )
            check("notice shows both real numbers", notice and "3" in notice and "5" in notice, notice)
            check("never shows an assistant error message for this", err is None, err)
            check("never shows a retry icon for this", not retry_btn)
            check("the optimistically-added user message is undone, not left in the chat", user_rows == 0, user_rows)
            check("the typed text is restored to the input box", restored == "doubt text for plan_limit_both", restored)

            print("\n# 413: PDF over the size cap only -> notice names only the size, not the page cap")
            notice, err, retry_btn, user_rows, restored = run_plan_limit_413_case(
                page, port,
                {"message": "x", "max_mb": 5, "max_pages": 30, "size_mb": 6.0, "pages": 2, "tier": "pro", "next_tier": "Max",
                 "exceeds_size": True, "exceeds_pages": False},
                "pro_size_only_limit",
            )
            check("notice shows pro's real 5MB cap", notice and "5" in notice, notice)
            check("notice never names the page cap when only size failed", notice and "30" not in notice, notice)
            check("never shows an assistant error message for this", err is None, err)
            check("never shows a retry icon for this", not retry_btn)
            check("the optimistically-added user message is undone, not left in the chat", user_rows == 0, user_rows)
            check("the typed text is restored to the input box", restored == "doubt text for pro_size_only_limit", restored)

            print("\n# 413: PDF over the new 30-page cap only -> notice names only the page cap, not the size")
            notice, err, retry_btn, user_rows, restored = run_plan_limit_413_case(
                page, port,
                {"message": "x", "max_mb": 5, "max_pages": 30, "size_mb": 4.5, "pages": 31, "tier": "max", "next_tier": None,
                 "exceeds_size": False, "exceeds_pages": True},
                "max_pages_only_limit",
            )
            check("notice shows max's real 30-page cap", notice and "30" in notice, notice)
            check("notice never names the size cap when only pages failed", notice and "5 MB" not in notice, notice)
            check("never shows an assistant error message for this", err is None, err)
            check("never shows a retry icon for this", not retry_btn)
            check("the optimistically-added user message is undone, not left in the chat", user_rows == 0, user_rows)
            check("the typed text is restored to the input box", restored == "doubt text for max_pages_only_limit", restored)

            print("\n# 413: bare-string detail (defense in depth) -> falls back gracefully, no hang, no throw")
            err = run_bare_string_413_case(page, port)
            check("loader is gone and some error message is shown (never a silent hang)", bool(err), err)

            print("\n# 500 / network-shaped failure -> generic retry message, loader stops, retry icon kept")
            err, retry_btn = run_generic_error_case(page, port, 500, "server_error")
            check("generic error message shown", bool(err), err)
            check("retry icon is kept", retry_btn)

            print("\n# 429 rate limit -> loader stops with some message (not the PDF-limit template)")
            err, retry_btn = run_generic_error_case(page, port, 429, "rate_limited")
            check("some error message is shown", bool(err), err)
            check("never shows the garbled PDF-limit template", err and "exceeds your plan" not in err, err)

            print("\n# Double-click Retry (AI message's retry-only button -> retryMessage): only one loader/spinner ever shows, only one retry request is sent")
            spinner_visible, spinner_after_done, call_count = run_double_click_retry_case(page, port)
            check("exactly one inline-regen-spinner while the retry is in flight (never two stacked)", spinner_visible == 1, spinner_visible)
            check("the spinner is cleaned up once the retried answer lands", spinner_after_done == 0, spinner_after_done)
            check("exactly one retry /chat call was sent for two rapid clicks (first attempt + one retry, not two)", call_count == 2, call_count)

            print("\n# Double-click Retry (user message's own Retry button -> retryUserMessage): same guard applies")
            spinner_visible, spinner_after_done, call_count = run_double_click_retry_case(
                page, port, button_selector='.message-row.user .action-btn[title="Retry"]')
            check("exactly one inline-regen-spinner while the retry is in flight (never two stacked)", spinner_visible == 1, spinner_visible)
            check("the spinner is cleaned up once the retried answer lands", spinner_after_done == 0, spinner_after_done)
            check("exactly one retry /chat call was sent for two rapid clicks (first attempt + one retry, not two)", call_count == 2, call_count)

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
