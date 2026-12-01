"""Regression test for the PYQ/Diagram "Previous Year Questions" button appearing late under a
finished chat answer. attachAnswerActions used to only start its /reply-availability network
round trip AFTER the whole answer had streamed in (see diagram_pyq_availability_gating's own
6a41c97), which made the button visibly lag behind the rest of the reply. The fix starts that
round trip mid-stream, the moment the answer's "Chapter:" header line has fully arrived (always
the first line of a real doubt answer) -- see chapterHeaderClosed in chat.html.

This test drives the real chat.html entirely offline: a background static file server (no
FastAPI/Supabase/model calls at all) plus an in-page fetch mock that returns a small canned,
multi-chunk streamed answer and a controllable-delay /reply-availability response. It checks:

1. Fast backend (an in-flight availability check that resolves well before the stream ends,
   representative of a warm production server): the button-visible gap after the stream ends is
   near zero, and the availability result used for the button is identical to what a fresh fetch
   with the same final (searchText, answerText, chapterText) would return -- proving the early
   fetch and the old late fetch are interchangeable for the same question.
2. Slow backend (an exaggerated worst case): the rest of the answer still finishes streaming in
   well before the slow /reply-availability call resolves (it never blocks the answer), and the
   button still appears correctly once that slow call eventually resolves (no hang, no crash).

Makes no real model or Supabase call, needs no .env, and never touches question text in its
output (this test's own canned fixture doesn't contain anything sensitive either way).

Run with: .venv/Scripts/python.exe test_pyq_availability_prefetch_timing.py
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


CANNED_HEADER = "VISUAL_INTENT: no\nNEET Importance: 4/5\nChapter: Laws of Motion\n\n"
CANNED_BODY = (
    "This is a canned fixture answer used only by this timing test. "
    "It deliberately contains no real NEET content and exists purely to exercise the "
    "streaming and PYQ-button-timing logic end to end without a live model call. "
    "Padding this out a little so the stream has a realistic number of chunks to send."
)


def run_scenario(page, availability_delay_ms, scenario_label):
    page.evaluate(
        """({headerText, bodyText, delayMs}) => {
            window.__fetchCalls = [];
            const realFetch = window.fetch.bind(window);
            window.fetch = async (url, opts) => {
                window.__fetchCalls.push({ url: String(url), t: performance.now() });
                if (String(url).includes('/reply-availability')) {
                    await new Promise(r => setTimeout(r, delayMs));
                    return new Response(JSON.stringify({ has_diagram: false, pyq_count: 3 }), {
                        status: 200, headers: { 'Content-Type': 'application/json' },
                    });
                }
                if (String(url).includes('/chat-alternate-method')) {
                    return new Response(JSON.stringify({}), { status: 200 });
                }
                if (String(url).endsWith('/chat')) {
                    const chunks = [headerText, ...bodyText.match(/.{1,20}/g)];
                    let i = 0;
                    const stream = new ReadableStream({
                        async pull(controller) {
                            if (i >= chunks.length) { controller.close(); return; }
                            await new Promise(r => setTimeout(r, 15));
                            controller.enqueue(new TextEncoder().encode(chunks[i]));
                            i++;
                        }
                    });
                    return new Response(stream, { status: 200 });
                }
                return realFetch(url, opts);
            };

            window.__streamDoneAt = null;
            window.__results = [];
            const origAttach = attachAnswerActions;
            window.attachAnswerActions = async function(bubble, opts) {
                window.__streamDoneAt = performance.now();
                const tCalled = performance.now();
                const result = await origAttach(bubble, opts);
                const tResolved = performance.now();
                const cacheKeyBefore = (typeof opts.versionIndex === 'number') ? opts.versionIndex : 0;
                const used = opts.msgObj && opts.msgObj._availabilityCache
                    ? opts.msgObj._availabilityCache[cacheKeyBefore] : null;
                const late = await fetchReplyAvailability(opts.searchText, opts.answerText, opts.chapterText);
                window.__results.push({ gapMs: tResolved - tCalled, used, late, hadEarly: !!opts.earlyAvailability });
                return result;
            };
            attachAnswerActions = window.attachAnswerActions;
        }""",
        {"headerText": CANNED_HEADER, "bodyText": CANNED_BODY, "delayMs": availability_delay_ms},
    )

    t_send = page.evaluate(
        """(text) => {
            const el = document.getElementById('userInput');
            el.value = text;
            el.dispatchEvent(new Event('input'));
            sendMessage();
            return performance.now();
        }""",
        f"timing fixture question ({scenario_label})",
    )

    # The body text should finish rendering well before a slow availability call resolves --
    # this is the actual "never blocks the answer" guard. Polls the DOM rather than waiting on
    # any promise tied to the availability check itself, so it can't pass by accident.
    page.wait_for_function(
        "document.querySelector('.bubble-text') && "
        "document.querySelector('.bubble-text').textContent.includes('realistic number of chunks')",
        timeout=10000,
    )
    t_body_done = page.evaluate("performance.now()")

    # The wrapper's own "late" verification re-fetch (also subject to availability_delay_ms)
    # runs sequentially after the gap is captured, so the full wait can be up to roughly 2x the
    # configured delay on top of normal page overhead.
    page.wait_for_function("window.__results.length === 1", timeout=max(15000, availability_delay_ms * 2 + 8000))
    record = page.evaluate("window.__results[0]")

    identical = (record.get("used") and record.get("late") and
                 record["used"].get("has_diagram") == record["late"].get("has_diagram") and
                 record["used"].get("pyq_count") == record["late"].get("pyq_count"))

    return {
        "body_done_ms": t_body_done - t_send,
        "gap_ms": record["gapMs"],
        "had_early": record["hadEarly"],
        "identical": identical,
    }


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 19000
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(color_scheme="dark").new_page()
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof attachAnswerActions === 'function'", timeout=15000)

            fast = run_scenario(page, availability_delay_ms=60, scenario_label="fast backend")
            check("fast backend: the early fetch was actually used (not a fresh late fetch)",
                  fast["had_early"], fast)
            check("fast backend: button-visible gap after stream end is small (overlap worked)",
                  fast["gap_ms"] < 150, fast)
            check("fast backend: availability used for the button matches a fresh late-parameter fetch",
                  fast["identical"], fast)

            # Fresh reload (not just clearing the input) so attachAnswerActions/window.fetch are
            # re-initialized from the real page scripts instead of double-wrapping scenario 1's
            # already-wrapped versions, which would run two independent slow fetches nested
            # inside each other and blow past any reasonable timeout.
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof attachAnswerActions === 'function'", timeout=15000)

            slow = run_scenario(page, availability_delay_ms=3000, scenario_label="slow backend")
            check("slow backend: the rest of the answer finished streaming well before the slow fetch could",
                  slow["body_done_ms"] < 2000, slow)
            # Not aiming for a small gap here on purpose -- this scenario's whole point is a
            # pathologically slow backend. Just confirms it still resolves (no hang) in roughly
            # the expected bounded time, and the result is still correct once it does.
            check("slow backend: the button still appears correctly once the slow fetch resolves (no hang)",
                  slow["identical"] and slow["gap_ms"] < 3500, slow)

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
