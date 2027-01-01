"""Playwright smoke test for the chat composer auto-resize fix: proves the textarea actually
grows/caps/shrinks in a real browser, not just that the JS parses.

Root cause (see the fix commit message): the single shared resize helper
(composerMaxHeight/autoResizeComposer in chat.app.js) replaces five separate inline copies of
"reset height to auto, then clamp to scrollHeight" that used to live in #userInput's 'input'
listener, #welcomeInput's two 'input' listeners (static markup + showWelcome()'s dynamic one), and
the voice-recognition onresult handler -- any one of which could drift from the others. This test
drives both textareas (#welcomeInput on the home screen, #userInput once a chat is open) through:
1-line / 3-line / 15-line text, a window resize while expanded, and the character-counter pill.

Drives the real page entirely offline: a background static file server (no FastAPI/Supabase/model
calls), same convention as test_a11y_playwright_smoke.py / test_student_pages_defer_smoke.py.

Run with: python test_chat_composer_autoresize_smoke.py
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


def textarea_height(page, selector):
    return page.eval_on_selector(selector, "el => el.getBoundingClientRect().height")


def set_text_and_fire_input(page, selector, text):
    page.eval_on_selector(
        selector,
        "(el, text) => { el.value = text; el.dispatchEvent(new Event('input', { bubbles: true })); }",
        text,
    )


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 27000
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    three_lines = "Line one.\nLine two.\nLine three."
    fifteen_lines = "\n".join(f"Line {i} of fifteen, long enough to matter." for i in range(1, 16))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page_errors = []

            # ---------------- #welcomeInput (home screen, before any chat exists) ----------------
            print("\n# chat.html home screen: #welcomeInput grows, caps at ~8 lines, and shrinks back")
            page = browser.new_context(color_scheme="dark", viewport={"width": 1280, "height": 900}).new_page()
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_selector("#welcomeInput", timeout=15000)

            h1 = textarea_height(page, "#welcomeInput")
            check("welcomeInput: 1-line (empty) height is the ~24px single-line minimum", 23 <= h1 <= 26, h1)

            set_text_and_fire_input(page, "#welcomeInput", three_lines)
            h3 = textarea_height(page, "#welcomeInput")
            check("welcomeInput: 3-line text grows the box taller than 1 line", h3 > h1 + 15, (h1, h3))

            set_text_and_fire_input(page, "#welcomeInput", fifteen_lines)
            info15 = page.eval_on_selector(
                "#welcomeInput",
                """el => {
                    const cs = getComputedStyle(el);
                    return { height: el.getBoundingClientRect().height, scrollHeight: el.scrollHeight,
                             overflowY: cs.overflowY, lineHeight: parseFloat(cs.lineHeight) };
                }""",
            )
            expected_cap = info15["lineHeight"] * 8
            check(
                "welcomeInput: 15-line text caps at ~8 lines instead of growing unbounded",
                abs(info15["height"] - expected_cap) < 2,
                (info15["height"], expected_cap),
            )
            check(
                "welcomeInput: once capped, overflow scrolls internally instead of clipping",
                info15["overflowY"] == "auto" and info15["scrollHeight"] > info15["height"],
                info15,
            )

            set_text_and_fire_input(page, "#welcomeInput", "")
            h_reset = textarea_height(page, "#welcomeInput")
            check("welcomeInput: clearing the text shrinks the box back to 1 line", abs(h_reset - h1) < 2, (h1, h_reset))

            # Window resize: with text still expanded, a much shorter viewport should re-clamp the
            # textarea to the new, smaller 40%-of-viewport-height cap.
            set_text_and_fire_input(page, "#welcomeInput", fifteen_lines)
            h_before_resize = textarea_height(page, "#welcomeInput")
            page.set_viewport_size({"width": 1280, "height": 400})
            page.wait_for_timeout(250)
            h_after_resize = textarea_height(page, "#welcomeInput")
            check(
                "welcomeInput: shrinking the window height re-clamps an already-expanded box",
                h_after_resize < h_before_resize and abs(h_after_resize - 160) < 2,
                (h_before_resize, h_after_resize),
            )
            page.set_viewport_size({"width": 1280, "height": 900})
            page.close()

            # ---------------- #userInput (the real composer, once a chat is open) ----------------
            print("\n# chat.html open chat: #userInput grows/caps/shrinks the same way, plus the char-counter pill")
            page = browser.new_context(color_scheme="dark", viewport={"width": 1280, "height": 900}).new_page()
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            # #userInput lives inside #inputArea, which starts display:none until a chat is open
            # -- wait for it to exist in the DOM rather than be visible, then flip visibility the
            # same way openChat()/sendMessage() do before they ever touch the network.
            page.wait_for_selector("#userInput", state="attached", timeout=15000)
            page.evaluate(
                "() => { document.getElementById('welcome').style.display = 'none'; "
                "document.getElementById('inputArea').style.display = 'block'; }"
            )
            page.wait_for_selector("#userInput", state="visible", timeout=5000)

            u_h1 = textarea_height(page, "#userInput")
            set_text_and_fire_input(page, "#userInput", fifteen_lines)
            u_info15 = page.eval_on_selector(
                "#userInput",
                "el => ({ height: el.getBoundingClientRect().height, lineHeight: parseFloat(getComputedStyle(el).lineHeight) })",
            )
            check(
                "userInput: 15-line text caps at ~8 lines (same shared helper as welcomeInput)",
                abs(u_info15["height"] - u_info15["lineHeight"] * 8) < 2,
                u_info15,
            )
            set_text_and_fire_input(page, "#userInput", "")
            u_h_reset = textarea_height(page, "#userInput")
            check("userInput: clearing the text shrinks the box back to 1 line", abs(u_h_reset - u_h1) < 2, (u_h1, u_h_reset))

            # Character-counter pill: hidden below 900 chars, a correctly-labelled pill above it,
            # sitting between the textarea and the voice button rather than as a stray line below.
            short_text = "short doubt text"
            set_text_and_fire_input(page, "#userInput", short_text)
            counter_hidden = page.eval_on_selector("#charCounter", "el => getComputedStyle(el).display")
            check("charCounter: stays hidden for ordinary short messages", counter_hidden == "none", counter_hidden)

            long_text = ("A sentence long enough to approach the character limit for this test. " * 14)[:960]
            set_text_and_fire_input(page, "#userInput", long_text)
            counter_info = page.eval_on_selector(
                "#charCounter",
                """el => {
                    const cs = getComputedStyle(el);
                    return { display: cs.display, text: el.textContent, borderRadius: cs.borderRadius, hasBg: cs.backgroundColor !== 'rgba(0, 0, 0, 0)' };
                }""",
            )
            check("charCounter: becomes visible past 900 characters", counter_info["display"] != "none", counter_info)
            check("charCounter: shows the right '<len>/1000' count", counter_info["text"] == "960/1000", counter_info["text"])
            check("charCounter: rendered as a pill (rounded corners + a background fill), not bare text", counter_info["borderRadius"] != "0px" and counter_info["hasBg"], counter_info)

            positions = page.evaluate(
                """() => {
                    const ta = document.getElementById('userInput').getBoundingClientRect();
                    const counter = document.getElementById('charCounter').getBoundingClientRect();
                    const voice = document.getElementById('voiceBtn').getBoundingClientRect();
                    return { textareaRight: ta.right, counterLeft: counter.left, voiceLeft: voice.left };
                }"""
            )
            check(
                "charCounter: sits between the textarea and the voice button (not below the row)",
                positions["textareaRight"] <= positions["counterLeft"] <= positions["voiceLeft"],
                positions,
            )
            page.close()

            check("no uncaught JS errors were thrown while driving either composer", not page_errors, page_errors)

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
