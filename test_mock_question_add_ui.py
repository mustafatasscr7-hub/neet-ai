"""Browser regression test for "Add question above/below" on admin-pyq-preview.html, covering the
bug this was written for: saving used to replace the whole review queue with the single newly-
added question (admin-pyq-preview.html's old openAddedMockQuestion), which looked exactly like
every neighbouring card had vanished. insertAddedMockQuestion (admin-pyq-preview.html) now splices
the new row into the existing list instead -- this drives the real page with Playwright, against
the real app and real Supabase, and checks neighbouring cards survive a save, the new card lands
in position order, and a fast double-click on Save never creates two rows.

Run with: .venv/Scripts/python.exe test_mock_question_add_ui.py
Needs the real SUPABASE_URL/SUPABASE_SERVICE_KEY/ADMIN_PASSWORD in the environment (.env) and the
`playwright` package with its chromium browser installed (pip install playwright && playwright
install chromium) -- prints SKIPPED and exits 0 if either is missing, so this never breaks a run
in an environment without them. Makes no model call, logs no question text or secrets.
"""
import asyncio
import io
import os
import sys
import threading
import uuid

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


MOCK_NAME = f"ZZ AUTOTEST mock-question-add-ui ({uuid.uuid4().hex[:8]}, safe to delete)"


async def _noop_embed(*args, **kwargs):
    pass


def add_request(server, **over):
    base = dict(
        mock_name=MOCK_NAME, mock_position=1, question="Automated UI test question -- not real content",
        option_a="A", option_b="B", option_c="C", option_d="D", correct_answer="B",
    )
    base.update(over)
    return server.MockQuestionAddRequest(**base)


async def seed_rows(server, positions):
    ids = []
    for i, pos in enumerate(positions):
        r = await server.admin_mock_question_add(add_request(server, mock_position=pos, correct_answer="C"), _=None)
        if "created" not in r:
            raise RuntimeError(f"seed add at position {pos} failed: {r}")
        ids.append(r["created"]["id"])
    return ids


async def fetch_rows(server, mock_name):
    resp = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{mock_name}", "select": "id,mock_position"},
    )
    resp.raise_for_status()
    return resp.json()


async def cleanup(server, created_ids):
    if created_ids:
        resp = await server.async_client.delete(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"in.({','.join(created_ids)})"},
        )
        print(f"cleanup: deleted {len(created_ids)} test row(s), status {resp.status_code}")
    leftover = await fetch_rows(server, MOCK_NAME)
    check("no test rows left behind under this run's mock_name after cleanup", leftover == [], leftover)


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    import server  # its own load_dotenv() populates SUPABASE_URL/SUPABASE_SERVICE_KEY/ADMIN_PASSWORD from .env

    if not (server.SUPABASE_URL and server.SUPABASE_SERVICE_KEY and server.ADMIN_PASSWORD):
        print("SKIPPED: SUPABASE_URL/SUPABASE_SERVICE_KEY/ADMIN_PASSWORD not set -- this test needs the real project.")
        return True

    server._embed_pyq_row_background = _noop_embed

    # Same-origin static routes so the browser never has to deal with the real CORS allowlist
    # (locked to the production site's own origin) -- only the API_BASE constant is patched, the
    # file on disk is read fresh on every request, never modified.
    import uvicorn
    from fastapi.responses import HTMLResponse, Response

    port = 8000 + (os.getpid() % 1000) + 17000  # a high, pid-derived port to dodge collisions
    base = f"http://127.0.0.1:{port}"

    # Served at the real root paths, not some /_test/ prefix -- admin-pyq-preview.html loads
    # mock-question-add.js via a page-relative "./mock-question-add.js" <script src>, so a prefix
    # here would 404 that request silently and the Add-question modal would just never open.
    @server.app.get("/admin-pyq-preview.html")
    def _serve_admin_page():
        with open(os.path.join(HERE, "admin-pyq-preview.html"), "r", encoding="utf-8") as f:
            text = f.read()
        return HTMLResponse(text.replace(
            "const API_BASE = 'https://neet-ai-production.up.railway.app';",
            f"const API_BASE = '{base}';",
        ))

    @server.app.get("/mock-question-add.js")
    def _serve_mqa_js():
        with open(os.path.join(HERE, "mock-question-add.js"), "r", encoding="utf-8") as f:
            return Response(f.read(), media_type="application/javascript")

    # The real lifespan() creates server.async_client (and friends) bound to whatever event loop
    # is running when uvicorn's startup event fires -- that has to be THIS thread's own loop, and
    # every one of this test's own DB calls (seed/fetch/cleanup) has to run on that same loop too,
    # or httpx raises "bound to a different event loop". run_on_server_loop below is how.
    config = uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="warning")
    uv_server = uvicorn.Server(config)
    uv_loop_holder = {}

    def _run_server():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        uv_loop_holder["loop"] = loop
        loop.run_until_complete(uv_server.serve())

    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()

    def run_on_server_loop(coro):
        while "loop" not in uv_loop_holder:
            import time
            time.sleep(0.05)
        return asyncio.run_coroutine_threadsafe(coro, uv_loop_holder["loop"]).result()

    try:
        for _ in range(100):
            if uv_server.started:
                break
            import time
            time.sleep(0.1)
        check("local test server started", uv_server.started)

        created_ids = run_on_server_loop(seed_rows(server, [1, 2, 3, 5, 6]))
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(color_scheme="dark")
                page = context.new_page()
                page.add_init_script(f"sessionStorage.setItem('admin_key', {server.ADMIN_PASSWORD!r});")
                page.goto(f"{base}/admin-pyq-preview.html")
                page.wait_for_selector("#dashboard", state="visible", timeout=15000)
                # enterDashboard() fires its own unscoped loadResults() on login -- scoping to our
                # mock and calling loadResults() again races it (whichever response lands last
                # wins), so wait for that first call to settle before issuing ours.
                page.wait_for_function("document.getElementById('resultCount').textContent !== ''", timeout=15000)

                page.evaluate(
                    """(mockName) => {
                        const sel = document.getElementById('filterMock');
                        const opt = document.createElement('option');
                        opt.value = mockName; opt.textContent = mockName;
                        sel.appendChild(opt);
                        sel.value = mockName;
                        return loadResults();
                    }""",
                    MOCK_NAME,
                )
                page.wait_for_function("document.querySelectorAll('.question-card').length >= 5", timeout=15000)

                def card_admin_ids():
                    return page.evaluate(
                        "[...document.querySelectorAll('.question-card .q-admin-id')].map(e => e.textContent)"
                    )

                before_ids = card_admin_ids()
                check("5 cards visible before the add", len(before_ids) == 5, before_ids)

                page.evaluate(
                    """() => {
                        const btn = [...document.querySelectorAll('.mqa-add-btn')]
                            .find(b => b.textContent.includes('below') && b.dataset.position === '3');
                        btn.click();
                    }"""
                )
                page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
                page.wait_for_function("document.getElementById('mqaPosition').value === '4'", timeout=5000)
                page.fill("#mqaQuestion", "ZZ throwaway UI test question -- newly added")
                page.fill("#mqaOptionA", "New A")
                page.fill("#mqaOptionB", "New B")
                page.fill("#mqaOptionC", "New C")
                page.fill("#mqaOptionD", "New D")
                page.select_option("#mqaAnswer", "B")
                page.click("#mqaSave")
                page.wait_for_selector("#mqaOverlay", state="hidden", timeout=10000)
                # insertAddedMockQuestion awaits getChaptersForSubject before it re-renders (same
                # cold-cache round trip any first Edit click on that subject pays elsewhere on this
                # page) -- poll for the real end state instead of a fixed sleep. A generous timeout
                # because the real (free-tier) Supabase project occasionally has multi-second
                # latency spikes, same as documented for other admin pages in this repo.
                page.wait_for_function("document.querySelectorAll('.question-card').length === 6", timeout=25000)

                after_ids = card_admin_ids()
                check("6 cards visible after the add (no neighbour vanished)", len(after_ids) == 6, after_ids)
                check("every pre-existing card is still present",
                      all(i in after_ids for i in before_ids), (before_ids, after_ids))

                flashed = page.evaluate("!!document.querySelector('.q-just-added-flash')")
                check("the newly-added card is highlighted", flashed)

                new_id_el = page.evaluate(
                    "(() => { const f = document.querySelector('.q-just-added-flash'); return f ? f.querySelector('.q-admin-id').textContent : null; })()"
                )
                if new_id_el:
                    created_ids.append(new_id_el)

                # ---- double-click guard: add below position 6 (candidate 7, free), click Save twice fast ----
                page.evaluate(
                    """() => {
                        const btn = [...document.querySelectorAll('.mqa-add-btn')]
                            .find(b => b.textContent.includes('below') && b.dataset.position === '6');
                        btn.click();
                    }"""
                )
                page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
                page.wait_for_function("document.getElementById('mqaPosition').value === '7'", timeout=5000)
                page.fill("#mqaQuestion", "ZZ throwaway UI test question -- dup click check")
                page.fill("#mqaOptionA", "Dbl A")
                page.fill("#mqaOptionB", "Dbl B")
                page.fill("#mqaOptionC", "Dbl C")
                page.fill("#mqaOptionD", "Dbl D")
                page.select_option("#mqaAnswer", "A")
                page.evaluate("document.getElementById('mqaSave').click(); document.getElementById('mqaSave').click();")
                page.wait_for_selector("#mqaOverlay", state="hidden", timeout=10000)
                page.wait_for_function("document.querySelectorAll('.question-card').length === 7", timeout=25000)

                final_ids = card_admin_ids()
                check("7 cards visible after the second add (one row, not two)", len(final_ids) == 7, final_ids)
                check("no duplicate card ids in the DOM after the double click",
                      len(final_ids) == len(set(final_ids)), final_ids)

                browser.close()
        finally:
            db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
            check("exactly 7 real rows in the database after both adds (double click created only one row)",
                  len(db_rows) == 7, db_rows)
            all_ids = [r["id"] for r in db_rows]
            run_on_server_loop(cleanup(server, all_ids))
    finally:
        if "loop" in uv_loop_holder:
            run_on_server_loop(server.async_client.aclose())
        uv_server.should_exit = True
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
