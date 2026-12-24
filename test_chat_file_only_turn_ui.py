"""Regression test for chat.html's side of the "file-only turn" fix.

Bug report: a student attaching a PDF with no text got a random question from it answered as
if that's what they'd asked, complete with a rating row and a "Previous Year Questions" button.
server.py's own half of the fix (see test_chat_file_only_turn.py) makes the model reply with
FILE_SUMMARY_MARKER + a short describe-and-ask message instead; this test covers chat.html's
side of reading that marker:

1. The FILE_SUMMARY: yes marker line is stripped from the displayed text (never shown raw).
2. No thumbs-up/down rating row on that message (Copy/Share/Retry/Read-aloud stay).
3. No "Previous Year Questions"/"Show Diagram" row, and no /reply-availability network call at
   all for that message -- a describe-and-ask reply was never a solved answer to search against.
4. The message persists with fileSummary:true (reload/version-switch keep the same treatment).
5. A normal, fully-formatted answer (NEET Importance/Chapter present, no marker) is completely
   unaffected -- still gets the rating row, same as before this change.

Drives the real chat.html entirely offline: a background static file server (no FastAPI/
Supabase/model calls) plus an in-page fetch mock for controlled /chat responses. Makes no real
network or model call, needs no .env.

Run with: .venv/Scripts/python.exe test_chat_file_only_turn_ui.py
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


def install_chat_stream_mock(page, reply_text):
    """Every /chat call streams back reply_text in one chunk; every other URL (sidebar save,
    usage banner, /reply-availability, /pyq) is tracked by URL and answered with a bland 200."""
    page.evaluate(
        """(reply) => {
            window.__fetchCalls = [];
            window.fetch = async (url, opts) => {
                const u = String(url);
                window.__fetchCalls.push(u);
                if (u.endsWith('/chat')) {
                    const stream = new ReadableStream({
                        start(controller) {
                            controller.enqueue(new TextEncoder().encode(reply));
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
        reply_text,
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

    port = 8000 + (os.getpid() % 1000) + 24000
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(color_scheme="dark").new_page()

            print("\n# A file-only-turn reply (FILE_SUMMARY: yes marker) renders clean, with no rating row and no PYQ/diagram row")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof sendMessage === 'function'", timeout=15000)
            install_chat_stream_mock(
                page,
                "FILE_SUMMARY: yes\n\nThis is a 27-page NEET practice PDF with many repeated MCQs and two figure pages.\nWhat would you like to do -- solve all, solve specific questions, explain a topic, or make notes?",
            )
            send_plain_text(page, "Describe this image and answer any NEET related content in it.")
            # .message-actions (buildActionsDiv) is appended only AFTER the final bubble text is
            # written -- waiting on it (not just on an empty .bubble-text container existing,
            # which the old condition did) avoids a race where the typing row is already gone but
            # the real text/actions haven't landed yet.
            page.wait_for_function(
                "document.querySelectorAll('.typing-row').length === 0 && !!document.querySelector('.message-row.ai .message-actions')",
                timeout=5000,
            )
            bubble_text = page.evaluate("document.querySelector('.message-row.ai .bubble-text')?.textContent || ''")
            check("the FILE_SUMMARY marker is stripped from the displayed text", "FILE_SUMMARY" not in bubble_text, bubble_text)
            check("the real description text is shown", "27-page" in bubble_text and "repeated MCQs" in bubble_text, bubble_text)
            has_rating = page.evaluate("!!document.querySelector('.message-row.ai .feedback-btn')")
            check("no thumbs-up/down rating row on this reply", not has_rating)
            has_copy = page.evaluate("!!document.querySelector('.message-row.ai .action-btn[title=\"Copy\"]')")
            check("Copy is still there (only the rating row is special-cased)", has_copy)
            has_retry = page.evaluate("!!document.querySelector('.message-row.ai .action-btn[title=\"Retry\"]')")
            check("Retry is still there", has_retry)
            has_pyq_row = page.evaluate("!!document.querySelector('.answer-actions-row')")
            check("no Diagram/PYQ action row on this reply", not has_pyq_row)
            # attachAnswerActions is only ever called when metaHtml is non-empty, which this
            # reply never has -- confirms no /reply-availability round trip was ever made either.
            called_availability = page.evaluate("window.__fetchCalls.some(u => u.includes('/reply-availability'))")
            check("no /reply-availability call was ever made for this reply", not called_availability, page.evaluate("window.__fetchCalls"))
            msg_file_summary = page.evaluate("currentConversation[currentConversation.length - 1].fileSummary")
            check("the stored message is flagged fileSummary:true", msg_file_summary is True, msg_file_summary)

            print("\n# A normal, fully-formatted answer is completely unaffected -- rating row still shows")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof sendMessage === 'function'", timeout=15000)
            install_chat_stream_mock(
                page,
                "VISUAL_INTENT: no\n\nNEET Importance: 4/5\nChapter: NCERT Class 11, Chapter 8 — Cell: The Unit of Life\n\n**Correct option: B) Mitochondria**\n- it is the site of aerobic respiration",
            )
            send_plain_text(page, "Which organelle is the powerhouse of the cell?")
            page.wait_for_function(
                "document.querySelectorAll('.typing-row').length === 0 && !!document.querySelector('.message-row.ai .message-actions')",
                timeout=5000,
            )
            has_rating_normal = page.evaluate("!!document.querySelector('.message-row.ai .feedback-btn')")
            check("a normal answer still gets the rating row", has_rating_normal)
            msg_file_summary_normal = page.evaluate("currentConversation[currentConversation.length - 1].fileSummary")
            check("a normal answer's stored message is NOT flagged fileSummary", not msg_file_summary_normal, msg_file_summary_normal)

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
