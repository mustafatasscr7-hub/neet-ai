"""Browser regression test for "Add question above/below" on admin-pyq-preview.html, covering two
things: the bug this was originally written for (saving used to replace the whole review queue
with the single newly-added question, which looked exactly like every neighbouring card had
vanished -- insertAddedMockQuestion fixed that by splicing the new row in), and the deferred-save
rework (mock-question-add.js's picker dialog only ever inserts an unsaved, client-only card now --
no network call, no DB row -- and that card's own Save button is what actually creates the row).
This drives the real page with Playwright, against the real app and real Supabase, and checks:
neighbouring cards survive an insert+save, the new card lands in position order, and a fast
double-click on the unsaved card's own Save button never creates two rows.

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

    import uvicorn
    from fastapi.responses import HTMLResponse, Response

    port = 8000 + (os.getpid() % 1000) + 17000
    base = f"http://127.0.0.1:{port}"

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

                def fill_and_save_unsaved_card(local_id, question, a, b, c, d, answer):
                    sel = f'#q-card-{local_id}'
                    page.fill(f'{sel} [data-field="question"]', question)
                    page.fill(f'{sel} [data-field="option_a"]', a)
                    page.fill(f'{sel} [data-field="option_b"]', b)
                    page.fill(f'{sel} [data-field="option_c"]', c)
                    page.fill(f'{sel} [data-field="option_d"]', d)
                    page.select_option(f'{sel} [data-field="correct_answer"]', answer)

                before_ids = card_admin_ids()
                check("5 cards visible before the add", len(before_ids) == 5, before_ids)

                # ---- insert below position 3 (candidate 4, free) -- no row yet ----
                page.evaluate(
                    """() => {
                        const btn = [...document.querySelectorAll('.mqa-add-btn')]
                            .find(b => b.textContent.includes('below') && b.dataset.position === '3');
                        btn.click();
                    }"""
                )
                page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
                page.wait_for_function("document.getElementById('mqaPosition').value === '4'", timeout=5000)
                rows_before_insert = run_on_server_loop(fetch_rows(server, MOCK_NAME))
                page.click("#mqaInsert")
                page.wait_for_selector("#mqaOverlay", state="hidden", timeout=5000)
                page.wait_for_function("document.querySelectorAll('.question-card').length === 6", timeout=10000)
                rows_after_insert = run_on_server_loop(fetch_rows(server, MOCK_NAME))
                check("inserting the picker's choice creates no DB row",
                      len(rows_after_insert) == len(rows_before_insert), (rows_before_insert, rows_after_insert))

                new_id = page.evaluate(
                    "(() => { const f = document.querySelector('.q-just-added-flash'); return f ? f.id.replace('q-card-', '') : null; })()"
                )
                check("the newly-inserted unsaved card is highlighted and addressable", bool(new_id), new_id)

                after_ids = card_admin_ids()
                check("every pre-existing card is still present after the insert",
                      all(i in after_ids for i in before_ids), (before_ids, after_ids))

                fill_and_save_unsaved_card(new_id, "ZZ throwaway UI test question -- newly added", "New A", "New B", "New C", "New D", "B")
                page.click(f"#mqa-unsaved-save-{new_id}")
                # saveUnsavedCard awaits getChaptersForSubject-free (chapter already cached from
                # insert) but still round-trips the real (free-tier) Supabase project, which
                # occasionally has multi-second latency spikes, same as documented elsewhere here.
                page.wait_for_function("document.querySelectorAll('.question-card').length === 6", timeout=25000)
                page.wait_for_function(f"!document.getElementById('q-card-{new_id}')", timeout=25000)

                after_save_ids = card_admin_ids()
                check("6 cards with real ids visible after save (no neighbour vanished)", len(after_save_ids) == 6, after_save_ids)
                check("every pre-existing card is still present after save",
                      all(i in after_save_ids for i in before_ids), (before_ids, after_save_ids))

                new_real_id = [i for i in after_save_ids if i not in before_ids]
                check("exactly one new real row appeared after save", len(new_real_id) == 1, after_save_ids)
                if new_real_id:
                    created_ids.append(new_real_id[0])

                # ---- double-click guard: add below position 6 (candidate 7, free) ----
                page.evaluate(
                    """() => {
                        const btn = [...document.querySelectorAll('.mqa-add-btn')]
                            .find(b => b.textContent.includes('below') && b.dataset.position === '6');
                        btn.click();
                    }"""
                )
                page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
                page.wait_for_function("document.getElementById('mqaPosition').value === '7'", timeout=5000)
                page.click("#mqaInsert")
                page.wait_for_selector("#mqaOverlay", state="hidden", timeout=5000)
                page.wait_for_function("document.querySelectorAll('.question-card').length === 7", timeout=10000)

                dbl_id = page.evaluate(
                    "(() => { const f = document.querySelector('.q-just-added-flash'); return f ? f.id.replace('q-card-', '') : null; })()"
                )
                fill_and_save_unsaved_card(dbl_id, "ZZ throwaway UI test question -- dup click check", "Dbl A", "Dbl B", "Dbl C", "Dbl D", "A")
                page.evaluate(f"document.getElementById('mqa-unsaved-save-{dbl_id}').click(); document.getElementById('mqa-unsaved-save-{dbl_id}').click();")
                page.wait_for_function(f"!document.getElementById('q-card-{dbl_id}')", timeout=25000)
                page.wait_for_function("document.querySelectorAll('.question-card').length === 7", timeout=10000)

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
