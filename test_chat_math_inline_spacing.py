"""Regression test for chat.html's inline-math spacing bug.

Bug report: in a rendered answer, an inline equation immediately followed by a word loses its
space -- "F = -kx for springs" rendered as "...kxfor springs" (no space at all between the
equation and the next word). Root cause (parseWithMath, chat.html): the model's own raw text
sometimes wraps right after an inline $...$ span with a single bare newline, not a space
(ordinary mid-sentence line-wrapping, not a paragraph break). marked's breaks:true option turns
that lone \\n into a bare <br>, which contributes no textual separator of its own -- so the
equation's closing </span> ends up sitting directly against the next word with nothing between
them (confirmed: textContent read "...kxfor springs...", no space, no \\n, nothing). A literal
space right after the equation (the far more common case) was never affected.

Fix: parseWithMath's inline-math regex now also matches a trailing bare line break (not a real
\\n\\n paragraph break) right after the closing $, and re-emits it as a real space before marked
ever sees it -- fixing the separator at the source instead of patching marked's own <br>
behavior after the fact.

Drives the real chat.html's parseWithMath() directly, offline, via a background static file
server (no FastAPI/Supabase/model calls). Makes no real network or model call, needs no .env.

Run with: .venv/Scripts/python.exe test_chat_math_inline_spacing.py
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


def rendered_text(page, markdown):
    html = page.evaluate("(s) => parseWithMath(s)", markdown)
    return page.evaluate(
        "(h) => { const d = document.createElement('div'); d.innerHTML = h; return d.textContent; }",
        html,
    )


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 25000
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(color_scheme="dark").new_page()
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof parseWithMath === 'function'", timeout=15000)

            print("\n# Inline math immediately followed by a line break and a word (the actual bug)")
            text = rendered_text(page, "The formula is $F = -kx$\nfor springs.")
            check(
                "a real space separates the equation from the next word",
                "kx for springs" in text,
                text,
            )
            check("no run-together 'kxfor'", "kxfor" not in text, text)

            print("\n# Inline math immediately followed by an ordinary space and a word (must still work)")
            text = rendered_text(page, "The formula is $F = -kx$ for springs.")
            check("space-separated case still renders correctly", "kx for springs" in text, text)

            print("\n# Inline math followed by a real paragraph break (\\n\\n) is left as a paragraph break, not collapsed to a space")
            text = rendered_text(page, "The formula is $F = -kx$\n\nfor springs.")
            check("the paragraph break is preserved, not replaced with a bare space", text.strip() == "The formula is F=\u2212kx\nfor springs.".strip(), text)

            print("\n# Inline math at the end of a sentence (no trailing word) renders unchanged")
            text = rendered_text(page, "The formula is $F = -kx$.")
            check("trailing punctuation right after the equation is untouched", "kx." in text, text)

            print("\n# Two inline equations on the same line, second one wrapped onto the next line")
            text = rendered_text(page, "Compare $a = 1$ and $b = 2$\nfor the two cases.")
            check("both equations render with real spaces around them", "a=1 and b=2 for the two cases" in text, text)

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
