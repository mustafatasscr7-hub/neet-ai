"""Regression test for chat.html's handling of a student question with no answer underneath it.

Bug report: reopening a saved chat whose last message is a question the student closed the tab
on mid-answer showed the loading logo spinning forever AND the retry arrow at the same time --
two conflicting "what's happening" signals on screen together, which read as broken.

This covers the two states renderMessageRange/streamAIResponse now keep apart:

1. Reopening such a chat (loadConversationFromSupabase) shows buildUnansweredAiRow's calm
   "This answer didn't finish." line + a single Retry button -- never a spinner, never the
   normal Copy/thumbs/Share/time action row (there's no real answer for those to act on).
2. While an answer is actually streaming in this tab (a fresh send), the normal action row stays
   hidden until the stream finishes -- never shown alongside the thinking indicator or mid-stream
   text, which is the other half of "two indicators at once".

Drives the real chat.html entirely offline: a background static file server (no FastAPI/
Supabase/model calls) plus an in-page fetch mock for controlled /chat responses. Makes no real
network or model call, needs no .env.

Run with: .venv/Scripts/python.exe test_chat_unanswered_reload_ui.py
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


def install_delayed_chat_stream_mock(page, chunk1, chunk2):
    """/chat streams chunk1, waits ~400ms, then streams chunk2 and closes -- long enough to
    check the mid-stream DOM state before the answer finishes. Every other URL (sidebar save,
    usage banner, /reply-availability, /pyq) is answered with a bland 200, same as the other
    chat.html UI tests."""
    page.evaluate(
        """([c1, c2]) => {
            window.fetch = async (url, opts) => {
                const u = String(url);
                if (u.endsWith('/chat')) {
                    const stream = new ReadableStream({
                        async start(controller) {
                            controller.enqueue(new TextEncoder().encode(c1));
                            await new Promise(r => setTimeout(r, 400));
                            controller.enqueue(new TextEncoder().encode(c2));
                            controller.close();
                        }
                    });
                    return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/plain' } });
                }
                if (u.includes('/reply-availability')) {
                    return new Response(JSON.stringify({ has_diagram: false, pyq_count: 0 }), { status: 200 });
                }
                return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
            };
        }""",
        [chunk1, chunk2],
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


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 25500
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(color_scheme="dark").new_page()

            print("\n# Reopening a chat whose last message never got an answer: calm notice + Retry, no spinner, no action row")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof loadConversationFromSupabase === 'function'", timeout=15000)
            chat = {
                "id": "fake-chat-1",
                "title": "Test chat",
                "updated_at": "2026-12-29T10:00:00Z",
                "messages": [
                    {"role": "user", "text": "What is the powerhouse of the cell?", "time": "2026-12-29T09:59:00Z"}
                ],
            }
            page.evaluate("(chat) => loadConversationFromSupabase(chat)", chat)
            page.wait_for_timeout(300)
            check("no spinner (.typing-row)", page.evaluate("document.querySelectorAll('.typing-row').length") == 0)
            check("no spinner (.thinking-orb)", page.evaluate("document.querySelectorAll('.thinking-orb').length") == 0)
            check("no normal action row on the unanswered AI row", not page.evaluate(
                "!!document.querySelector('.message-row.ai .message-actions')"
            ))
            notice_text = page.evaluate("document.querySelector('.unanswered-notice-text')?.textContent || ''")
            check("the \"didn't finish\" line is shown", "didn't finish" in notice_text, notice_text)
            has_retry = page.evaluate("!!document.querySelector('.unanswered-retry-btn')")
            check("a single Retry button is shown", has_retry)

            print("\n# While an answer is actually streaming, the action row stays hidden until the stream finishes")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof sendMessage === 'function'", timeout=15000)
            # chunk1 carries a leading marker line (a real streamed answer always does -- see
            # streamAIResponse's own VISUAL_INTENT peek) so its newline ends that peek right
            # after this chunk, instead of the peek's own 64-byte buffering silently merging
            # both chunks into one before anything renders.
            install_delayed_chat_stream_mock(page, "VISUAL_INTENT: no\nMitochondria is the powerhouse", " of the cell.")
            send_plain_text(page, "Which organelle is the powerhouse of the cell?")
            # Mid-stream: the typing row is removed the instant the first chunk's bytes arrive
            # (synchronously, before the second chunk's ~400ms-delayed await even starts) -- that's
            # the checkpoint to catch, not the text itself. (The real text only gets its own
            # throttled re-render once 100ms of wall-clock time has actually passed since the last
            # one -- a short, one-chunk test answer like this one runs the whole per-character loop
            # in a single JS tick with no such gap, so it isn't painted until the final render after
            # the stream ends -- a fixture-timing quirk, not a property of the real, much longer
            # answers this throttle is tuned for.)
            page.wait_for_function(
                "document.querySelectorAll('.typing-row').length === 0",
                timeout=5000,
            )
            check("no action row yet while the answer is still streaming in", not page.evaluate(
                "!!document.querySelector('.message-row.ai .message-actions')"
            ))
            # Now let the stream finish.
            page.wait_for_function(
                "!!document.querySelector('.message-row.ai .message-actions')",
                timeout=5000,
            )
            has_copy = page.evaluate("!!document.querySelector('.message-row.ai .action-btn[title=\"Copy\"]')")
            check("the normal action row (Copy) appears once the stream finishes", has_copy)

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
