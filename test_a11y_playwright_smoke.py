"""Playwright smoke test for the accessibility-labelling audit (aria-label on icon-only buttons,
alt on question images): proves the fix actually works in a real browser, not just in the static
source scan (test_a11y_labels_scan.py) -- real computed attribute values, in both languages, on
real rendered question images.

1. chat.html: the four icon-only buttons the audit named (sidebar toggle, #welcomeSend, #sendBtn,
   #shareFooterBtn) all have a non-empty aria-label in English, and in Hindi after a live language
   switch (no reload) -- proving data-i18n-aria-label's re-scan actually works, not just the
   initial render.
2. pyqbank.html: a rendered question's stem and option diagrams both get a non-empty alt; the stem
   diagram's alt updates live on a language switch (data-i18n-alt), matching chat.html's buttons.
3. mocktest.html: same two image checks, in its own test-taking view.

Drives the real pages entirely offline: a background static file server (no FastAPI/Supabase/
model calls) plus an in-page fetch mock, same convention as test_chat_file_only_turn_ui.py /
test_student_pages_defer_smoke.py.

Run with: python test_a11y_playwright_smoke.py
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


QUESTION_WITH_DIAGRAMS = {
    "id": "q-a11y-1", "subject": "Biology", "chapter": "Cell: The Unit of Life", "year": 2023,
    "question": "Which organelle is shown below?",
    "diagram_url": "https://example.invalid/stem.png",
    "option_a": "Mitochondria", "option_a_diagram_url": "https://example.invalid/opt-a.png",
    "option_b": "Nucleus", "option_b_diagram_url": None,
    "option_c": "Ribosome", "option_c_diagram_url": None,
    "option_d": "Golgi body", "option_d_diagram_url": None,
    "correct_answer": "a", "difficulty": "Easy", "question_type": "mcq",
}


def install_fetch_mock(page, extra_json=None):
    page.evaluate(
        """(extra) => {
            window.fetch = async (url, opts) => {
                const u = String(url);
                if (u.includes('/pyq-browse')) {
                    return new Response(JSON.stringify({ questions: [extra.q], total_count: 1, has_more: false }),
                        { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                if (u.endsWith('/mock-tests/attempts') && opts && opts.method === 'POST') {
                    return new Response(JSON.stringify({
                        attempt_id: 'att-1', kind: 'random', questions: [extra.q], total: 1,
                        duration_seconds: 12000, started_at: new Date().toISOString(),
                        deadline_at: new Date(Date.now() + 12000000).toISOString(),
                        server_now: new Date().toISOString(), grace_seconds: 60,
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                return new Response(JSON.stringify({ chapters: [], total: 0, questions: [], mocks: [] }),
                    { status: 200, headers: { 'Content-Type': 'application/json' } });
            };
        }""",
        {"q": extra_json or QUESTION_WITH_DIAGRAMS},
    )


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 26000
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=HERE, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # ---------------- chat.html: the four buttons, in English then Hindi ----------------
            print("\n# chat.html: sidebar toggle / welcomeSend / sendBtn / shareFooterBtn all have a non-empty aria-label")
            page = browser.new_context(color_scheme="dark").new_page()
            page.add_init_script("window.localStorage.setItem('neet_lang', 'en');")
            page.goto(f"http://127.0.0.1:{port}/chat.html")
            page.wait_for_function("typeof setLang === 'function'", timeout=15000)

            def aria_labels_en():
                return page.evaluate(
                    """() => ({
                        sidebar: document.querySelector('[onclick="toggleSidebar()"]')?.getAttribute('aria-label') || '',
                        welcomeSend: document.getElementById('welcomeSend')?.getAttribute('aria-label') || '',
                        sendBtn: document.getElementById('sendBtn')?.getAttribute('aria-label') || '',
                        shareFooterBtn: document.getElementById('shareFooterBtn')?.getAttribute('aria-label') || '',
                    })"""
                )

            labels_en = aria_labels_en()
            for key, val in labels_en.items():
                check(f"chat.html ({key}): non-empty aria-label in English", bool(val.strip()), (key, val))

            page.evaluate("() => setLang('hi')")
            labels_hi = aria_labels_en()
            for key, val in labels_hi.items():
                check(f"chat.html ({key}): non-empty aria-label in Hindi after a live language switch", bool(val.strip()), (key, val))
                check(f"chat.html ({key}): the Hindi label actually differs from the English one (really translated, not just copied)",
                      val != labels_en[key], (key, labels_en[key], val))
            page.close()

            # ---------------- pyqbank.html: rendered question images have alt ----------------
            print("\n# pyqbank.html: a rendered question's stem + option diagrams both have a non-empty alt")
            page = browser.new_context(color_scheme="dark").new_page()
            page.add_init_script("window.localStorage.setItem('neet_lang', 'en');")
            page.goto(f"http://127.0.0.1:{port}/pyqbank.html")
            page.wait_for_function("typeof showQuestions === 'function'", timeout=15000)
            install_fetch_mock(page)
            page.evaluate("() => showQuestions('Biology', 11, 'Cell: The Unit of Life')")
            page.wait_for_selector("img.q-img", timeout=5000)
            stem_alt_en = page.evaluate("document.querySelector('img.q-img')?.alt || ''")
            opt_alt_en = page.evaluate("document.querySelector('img.q-opt-img')?.alt || ''")
            check("pyqbank.html: stem diagram has a non-empty alt", bool(stem_alt_en.strip()), stem_alt_en)
            check("pyqbank.html: option A diagram has a non-empty alt", bool(opt_alt_en.strip()), opt_alt_en)

            page.evaluate("() => setLang('hi')")
            stem_alt_hi = page.evaluate("document.querySelector('img.q-img')?.alt || ''")
            check("pyqbank.html: stem diagram alt updates live on a language switch (data-i18n-alt)",
                  bool(stem_alt_hi.strip()) and stem_alt_hi != stem_alt_en, (stem_alt_en, stem_alt_hi))
            page.close()

            # ---------------- mocktest.html: rendered question images have alt ----------------
            print("\n# mocktest.html: a rendered question's stem + option diagrams both have a non-empty alt")
            page = browser.new_context(color_scheme="dark").new_page()
            page.add_init_script("window.localStorage.setItem('neet_lang', 'en');")
            page.goto(f"http://127.0.0.1:{port}/mocktest.html")
            page.wait_for_function("typeof loadQuestions === 'function'", timeout=15000)
            install_fetch_mock(page)
            page.evaluate(
                """() => {
                    window.localStorage.clear();
                    window.localStorage.setItem('neet_lang', 'en');
                }"""
            )

            class FakeAuth:
                pass

            # loadQuestions() requires a logged-in session before it will fetch -- stub
            # client.auth.getSession() rather than going through a real login flow.
            page.evaluate(
                """() => {
                    client.auth.getSession = async () => ({ data: { session: { access_token: 'fake', user: { id: 'u1' } } } });
                }"""
            )
            page.evaluate("() => loadQuestions(null, null)")
            page.wait_for_selector("img.q-img", timeout=5000)
            m_stem_alt = page.evaluate("document.querySelector('img.q-img')?.alt || ''")
            m_opt_alt = page.evaluate("document.querySelector('img.q-opt-img')?.alt || ''")
            check("mocktest.html: stem diagram has a non-empty alt", bool(m_stem_alt.strip()), m_stem_alt)
            check("mocktest.html: option A diagram has a non-empty alt", bool(m_opt_alt.strip()), m_opt_alt)
            page.close()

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
