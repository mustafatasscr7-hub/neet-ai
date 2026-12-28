"""Browser regression tests for the deferred-save rework of "Add question above/below"
(mock-question-add.js + admin-pyq-preview.html's review queue + contractor-pdf-review.html's
Needs fix queue -- admin-pdf-review.html's own blocks[] flow is covered end to end, including
occupied-position-at-save and double-click, by test_pdf_review_mock_tabs_and_add.py instead,
since that page already has its own unsaved-until-saved card lifecycle).

The dialog only ever picks a position now -- no network call, no DB row. Each page inserts its
own unsaved, editable card and only writes a row once that card's own Save button is clicked. This
file covers what the other mock-question-add test files don't:
  * occupied position is refused at Save (not at insert), with no row created;
  * a card inserted-but-not-saved survives a mock/subject filter switch, an unrelated re-render,
    and a full page reload (restored from its per-mock localStorage draft, with a notice);
  * the "N unsaved" counter text tracks inserts/saves/removes;
  * Remove deletes a card from the DOM and from localStorage with zero network calls, and it does
    not reappear after a reload;
  * a fast double-click on the contractor Needs-fix queue's own unsaved-card Save button creates
    only one row (admin-pyq-preview.html's and admin-pdf-review.html's equivalents are already
    covered by test_mock_question_add_ui.py / test_pdf_review_mock_tabs_and_add.py).

Uses the fixed mock_name "ZZ Test Draft Add" (not uuid-suffixed) -- any pre-existing rows under it
are deleted before this test starts (same defensive cleanup test_pdf_review_mock_tabs_and_add.py
already uses for its own fixed name), and zero rows/localStorage keys are verified left behind
afterward.

Run with: .venv/Scripts/python.exe test_mock_add_defer_save.py
Needs the real SUPABASE_URL/SUPABASE_SERVICE_KEY/ADMIN_PASSWORD (and, for the contractor section,
CONTRACTOR_PDF_KEY) in the environment (.env) and the `playwright` package with its chromium
browser installed -- prints SKIPPED and exits 0 if either is missing. Makes no model call, logs
no question text or secrets.
"""
import asyncio
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pytest
from conftest import assert_no_new_check_failures

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    """Same pytest-visibility gap as test_answer_quality_fixes.py/test_no_service_key_bearer.py --
    without this, pytest reports every test_* function here as PASSED regardless of what
    check() recorded, since none of them use a bare assert."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


MOCK_NAME = "ZZ Test Draft Add"


async def _noop_embed(*args, **kwargs):
    pass


def add_request(server, **over):
    base = dict(
        mock_name=MOCK_NAME, mock_position=1, question="Automated test question -- not real content",
        option_a="A", option_b="B", option_c="C", option_d="D", correct_answer="B",
    )
    base.update(over)
    return server.MockQuestionAddRequest(**base)


async def fetch_rows(server, mock_name, select="id"):
    resp = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{mock_name}", "select": select},
    )
    resp.raise_for_status()
    return resp.json()


async def cleanup_rows(server, mock_name):
    rows = await fetch_rows(server, mock_name)
    ids = [str(r["id"]) for r in rows]
    if ids:
        resp = await server.async_client.delete(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"in.({','.join(ids)})"},
        )
        print(f"cleanup: deleted {len(ids)} test row(s) for {mock_name!r}, status {resp.status_code}")
    leftover = await fetch_rows(server, mock_name)
    check(f"no test rows left behind under {mock_name!r} after cleanup", leftover == [], leftover)


def _start_server(server, routes):
    import uvicorn
    port = 8000 + (os.getpid() % 1000) + 29700 + (hash(threading.current_thread()) % 500)
    base = f"http://127.0.0.1:{port}"
    routes(base)
    config = uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="warning")
    uv_server = uvicorn.Server(config)
    uv_loop_holder = {}

    def _run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        uv_loop_holder["loop"] = loop
        loop.run_until_complete(uv_server.serve())

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()

    def run_on_server_loop(coro):
        while "loop" not in uv_loop_holder:
            time.sleep(0.05)
        return asyncio.run_coroutine_threadsafe(coro, uv_loop_holder["loop"]).result()

    for _ in range(100):
        if uv_server.started:
            break
        time.sleep(0.1)
    check("local test server started", uv_server.started)
    return base, uv_server, thread, run_on_server_loop


def _stop_server(server, uv_server, thread, run_on_server_loop):
    run_on_server_loop(server.async_client.aclose())
    uv_server.should_exit = True
    thread.join(timeout=5)


def _serve_text_routes(server, names):
    from fastapi.responses import Response
    for name, media in names:
        path = os.path.join(HERE, name)

        def _make(path=path, media=media):
            def _serve():
                with open(path, "r", encoding="utf-8") as f:
                    return Response(f.read(), media_type=media)
            return _serve
        server.app.add_api_route("/" + name, _make(), methods=["GET"])


def test_admin_review_queue(server, sync_playwright):
    from fastapi.responses import HTMLResponse

    def routes(base):
        @server.app.get("/admin-pyq-preview.html")
        def _serve_admin_page():
            with open(os.path.join(HERE, "admin-pyq-preview.html"), "r", encoding="utf-8") as f:
                text = f.read()
            return HTMLResponse(text.replace(
                "const API_BASE = 'https://neet-ai-production.up.railway.app';", f"const API_BASE = '{base}';",
            ))
        _serve_text_routes(server, [("mock-question-add.js", "application/javascript"),
                                     ("confirm-modal.js", "application/javascript"),
                                     ("math-format.js", "application/javascript")])

    base, uv_server, thread, run_on_server_loop = _start_server(server, routes)
    try:
        run_on_server_loop(cleanup_rows(server, MOCK_NAME))
        # One real row at position 5 -- used below for the occupied-position-at-save check.
        seed = run_on_server_loop(server.admin_mock_question_add(add_request(server, mock_position=5), _=None))
        check("seed row at position 5 created", "created" in seed, seed)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            page.on("console", lambda msg: print("CONSOLE:", msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: print("PAGEERROR:", exc))
            page.add_init_script(f"sessionStorage.setItem('admin_key', {server.ADMIN_PASSWORD!r});")
            page.goto(f"{base}/admin-pyq-preview.html")
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            page.wait_for_function("document.getElementById('resultCount').textContent !== ''", timeout=15000)
            page.evaluate(
                "(m) => { const sel = document.getElementById('filterMock'); const opt = document.createElement('option'); "
                "opt.value = m; opt.textContent = m; sel.appendChild(opt); sel.value = m; return loadResults(); }",
                MOCK_NAME,
            )
            page.wait_for_function("document.querySelectorAll('.question-card').length === 1", timeout=15000)

            def insert_unsaved(neighbor_position, direction="below"):
                count_before = page.evaluate("window.__test.mockUnsavedCards.length")
                page.evaluate(
                    "(args) => { const btn = [...document.querySelectorAll('.mqa-add-btn')].find(b => b.textContent.includes(args.dir) && b.dataset.position === args.pos); btn.click(); }",
                    {"pos": neighbor_position, "dir": direction},
                )
                page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
                page.wait_for_function("document.getElementById('mqaPositionHint').textContent !== 'Checking positions...'", timeout=10000)
                page.click("#mqaInsert")
                page.wait_for_selector("#mqaOverlay", state="hidden", timeout=5000)
                # Waits for mockUnsavedCards itself to grow, not the (2s, auto-removed) flash
                # class or any .mqa-unsaved-badge -- a prior still-unsaved card's badge already
                # satisfies that selector, and insertUnsavedMockCard's own getChaptersForSubject
                # await can occasionally outlast a 2s flash under real backend latency.
                page.wait_for_function(
                    "(n) => window.__test.mockUnsavedCards.length > n", arg=count_before, timeout=25000,
                )
                return page.evaluate("window.__test.mockUnsavedCards[window.__test.mockUnsavedCards.length - 1].id")

            def fill(local_id, question, a, b, c, d, answer=""):
                sel = f'#q-card-{local_id}'
                page.fill(f'{sel} [data-field="question"]', question)
                page.fill(f'{sel} [data-field="option_a"]', a)
                page.fill(f'{sel} [data-field="option_b"]', b)
                page.fill(f'{sel} [data-field="option_c"]', c)
                page.fill(f'{sel} [data-field="option_d"]', d)
                if answer:
                    page.select_option(f'{sel} [data-field="correct_answer"]', answer)

            # ---- insert creates no row; the counter reflects it ----
            rows_before = run_on_server_loop(fetch_rows(server, MOCK_NAME))
            local_a = insert_unsaved("5", "above")  # candidate position 4
            rows_after_insert = run_on_server_loop(fetch_rows(server, MOCK_NAME))
            check("inserting the picker's choice creates no DB row", len(rows_after_insert) == len(rows_before), (rows_before, rows_after_insert))
            check("'1 unsaved' shown in the result count", "1 unsaved" in page.evaluate("document.getElementById('resultCount').textContent"))

            # ---- survives a mock/subject filter switch ----
            fill(local_a, "ZZ draft add -- survives filter switch", "FA A", "FA B", "FA C", "FA D")
            page.select_option("#filterSubject", "Chemistry")
            page.wait_for_load_state("networkidle")
            page.select_option("#filterSubject", "")
            page.wait_for_load_state("networkidle")
            page.wait_for_function(f"!!document.getElementById('q-card-{local_a}')", timeout=10000)
            text_after_switch = page.evaluate(f'document.querySelector(\'#q-card-{local_a} [data-field="question"]\').value')
            check("the unsaved card and its typed text survive a subject filter switch", text_after_switch == "ZZ draft add -- survives filter switch", text_after_switch)

            # ---- survives an unrelated re-render ----
            page.evaluate("renderResults()")
            text_after_rerender = page.evaluate(f'document.querySelector(\'#q-card-{local_a} [data-field="question"]\').value')
            check("the unsaved card and its typed text survive an unrelated renderResults()", text_after_rerender == "ZZ draft add -- survives filter switch", text_after_rerender)

            # ---- occupied position is refused at Save, no row created ----
            local_b = insert_unsaved("5", "below")  # candidate position 6 -- free, then forced onto 5 below
            page.evaluate(f'document.querySelector(\'#q-card-{local_b} [data-field="question"]\').closest(".question-card")')
            # Force this card onto the already-occupied position 5 the same way a stale picker
            # snapshot could (position isn't re-validated client-side at save time -- the server
            # is the real check here, see MockQuestionAdd.saveNewRow's own comment).
            page.evaluate(
                "(id) => { window.__test.currentRows.find(r => r.id === id).mock_position = 5; }", local_b,
            )
            fill(local_b, "ZZ draft add -- occupied position", "OC A", "OC B", "OC C", "OC D")
            rows_before_occupied = run_on_server_loop(fetch_rows(server, MOCK_NAME))
            page.click(f"#mqa-unsaved-save-{local_b}")
            page.wait_for_function(f"document.getElementById('mqa-unsaved-error-{local_b}').textContent !== ''", timeout=15000)
            error_text = page.evaluate(f"document.getElementById('mqa-unsaved-error-{local_b}').textContent")
            check("occupied position shows the plain server error", "already used" in error_text, error_text)
            rows_after_occupied = run_on_server_loop(fetch_rows(server, MOCK_NAME))
            check("no row was created for the occupied-position attempt", len(rows_after_occupied) == len(rows_before_occupied), (rows_before_occupied, rows_after_occupied))

            # ---- Remove: no network call, DOM gone, localStorage cleared ----
            requests_during_remove = []
            page.on("request", lambda req: requests_during_remove.append(req.url) if "/admin/" in req.url or "/contractor/" in req.url else None)
            page.click(f'#q-card-{local_b} button[onclick*="removeUnsavedCard"]')
            page.wait_for_function(f"!document.getElementById('q-card-{local_b}')", timeout=5000)
            check("Remove made no API request", requests_during_remove == [], requests_during_remove)
            unsaved_count_after_remove = page.evaluate("window.__test.mockUnsavedCards.length")
            check("removed card is gone from the unsaved tracking array", unsaved_count_after_remove == 1, unsaved_count_after_remove)

            # ---- reload: the remaining unsaved card (A) is restored from localStorage, with a notice ----
            # Field edits persist to localStorage on an 800ms debounce (scheduleUnsavedPersist) --
            # wait for that write to actually land before reloading, rather than racing it.
            page.wait_for_function(
                "(mock) => { const raw = localStorage.getItem('mqa-unsaved-admin-review-' + encodeURIComponent(mock)); "
                "if (!raw) return false; return JSON.parse(raw).some(c => c.question === 'ZZ draft add -- survives filter switch'); }",
                arg=MOCK_NAME, timeout=10000,
            )
            page.reload()
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            page.wait_for_function("document.getElementById('resultCount').textContent !== ''", timeout=15000)
            # unsavedCardHtml renders two .mqa-unsaved-badge spans per card (meta row + admin
            # bar) -- count distinct cards, not badge spans.
            page.wait_for_function("document.querySelectorAll('.question-card:has(.mqa-unsaved-badge)').length === 1", timeout=15000)
            restored_text = page.evaluate('document.querySelector(\'[data-field="question"]\').value')
            check("A's typed text is restored from localStorage after a reload", restored_text == "ZZ draft add -- survives filter switch", restored_text)
            check("a restored card shows the 'restored from a draft' notice", page.evaluate("!!document.querySelector('.q-just-added-note')"))
            check("'1 unsaved' still shown after reload", "1 unsaved" in page.evaluate("document.getElementById('resultCount').textContent"))

            # ---- save the restored card; exactly one new row, with the right fields ----
            restored_id = page.evaluate("document.querySelector('.mqa-unsaved-badge').closest('.question-card').id.replace('q-card-', '')")
            page.select_option(f'#q-card-{restored_id} [data-field="correct_answer"]', "A")
            page.click(f"#mqa-unsaved-save-{restored_id}")
            page.wait_for_function(f"!document.querySelector('.mqa-unsaved-badge')", timeout=25000)
            check("'1 unsaved' no longer shown once the only unsaved card is saved",
                  "unsaved" not in page.evaluate("document.getElementById('resultCount').textContent"))

            db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME, select="id,question,option_a,option_b,option_c,option_d,correct_answer,mock_position,subject"))
            saved_row = next((r for r in db_rows if r["question"] == "ZZ draft add -- survives filter switch"), None)
            check("exactly one new row beyond the seed row", len(db_rows) == 2, db_rows)
            check("saved row has the right fields", bool(saved_row) and saved_row["option_a"] == "FA A" and saved_row["option_d"] == "FA D"
                  and saved_row["correct_answer"] == "A" and saved_row["mock_position"] == 4 and saved_row["subject"] == "Physics", saved_row)

            leftover_storage = page.evaluate(
                "Object.keys(localStorage).filter(k => k.startsWith('mqa-unsaved-admin-review-')).length"
            )
            check("no leftover localStorage draft once every unsaved card is saved/removed", leftover_storage == 0, leftover_storage)

            browser.close()
    finally:
        run_on_server_loop(cleanup_rows(server, MOCK_NAME))
        _stop_server(server, uv_server, thread, run_on_server_loop)


def test_contractor_needs_fix_queue(server, sync_playwright):
    from fastapi.responses import HTMLResponse

    def routes(base):
        @server.app.get("/contractor-pdf-review.html")
        def _serve_contractor_page():
            with open(os.path.join(HERE, "contractor-pdf-review.html"), "r", encoding="utf-8") as f:
                text = f.read()
            return HTMLResponse(text.replace("const API_BASE = '/api';", "const API_BASE = '';"))
        _serve_text_routes(server, [("mock-question-add.js", "application/javascript"),
                                     ("confirm-modal.js", "application/javascript"),
                                     ("math-format.js", "application/javascript")])

    base, uv_server, thread, run_on_server_loop = _start_server(server, routes)
    try:
        run_on_server_loop(cleanup_rows(server, MOCK_NAME))
        server.CONTRACTOR_PDF_KEY = server.CONTRACTOR_PDF_KEY or "zz-test-contractor-key-draft-add"
        # One real needs_fix row so the Needs fix queue (and its mock filter) has something to
        # scope to -- the add buttons only render for source='mock' rows with a mock_position.
        seed = run_on_server_loop(server.admin_mock_question_add(add_request(server, mock_position=20), _=None))
        check("seed row at position 20 created", "created" in seed, seed)
        seed_id = seed["created"]["id"]
        run_on_server_loop(server.async_client.patch(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"eq.{seed_id}"}, json={"review_status": "needs_fix", "review_note": "test note"},
        ))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            page.add_init_script(f"sessionStorage.setItem('admin_key', {server.CONTRACTOR_PDF_KEY!r});")
            page.goto(f"{base}/contractor-pdf-review.html")
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            page.evaluate("mockMode = true; openFixList();")
            page.wait_for_function("document.getElementById('fixListMockFilter').options.length > 1", timeout=15000)
            # Scopes to this test's own mock -- the real queue has other mocks' needs-fix rows in it.
            page.evaluate(
                "(m) => { document.getElementById('fixListMockFilter').value = m; renderFixList(); }", MOCK_NAME,
            )
            page.wait_for_function("document.querySelectorAll('.q-block').length === 1", timeout=15000)

            def insert_unsaved(direction="below"):
                count_before = page.evaluate("window.__test.mockUnsavedFixCards.length")
                page.evaluate(
                    "(dir) => { const btn = [...document.querySelectorAll('.mqa-add-btn')].find(b => b.textContent.includes(dir)); btn.click(); }",
                    direction,
                )
                page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
                page.wait_for_function("document.getElementById('mqaPositionHint').textContent !== 'Checking positions...'", timeout=10000)
                page.click("#mqaInsert")
                page.wait_for_selector("#mqaOverlay", state="hidden", timeout=5000)
                page.wait_for_function(
                    "(n) => window.__test.mockUnsavedFixCards.length > n", arg=count_before, timeout=25000,
                )
                return page.evaluate("window.__test.mockUnsavedFixCards[window.__test.mockUnsavedFixCards.length - 1].id")

            def fill(local_id, question, a, b, c, d, answer):
                sel = f'#fix-card-{local_id}'
                page.fill(f'{sel} [data-field="question"]', question)
                page.fill(f'{sel} [data-field="option_a"]', a)
                page.fill(f'{sel} [data-field="option_b"]', b)
                page.fill(f'{sel} [data-field="option_c"]', c)
                page.fill(f'{sel} [data-field="option_d"]', d)
                page.select_option(f'{sel} [data-field="correct_answer"]', answer)

            local_a = insert_unsaved("below")
            check("'1 unsaved' shown in the fix list summary", "1 unsaved" in page.evaluate("document.getElementById('fixListSummary').textContent"))
            fill(local_a, "ZZ draft fix -- survives reopen", "FX A", "FX B", "FX C", "FX D", "B")

            # ---- survives closing and reopening the Needs fix overlay (its own "tab switch") ----
            page.click("#fixListOverlay button[onclick='closeFixList()']")
            page.evaluate("openFixList()")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 2", timeout=15000)
            text_after_reopen = page.evaluate(f'document.querySelector(\'#fix-card-{local_a} [data-field="question"]\').value')
            check("the unsaved fix card and its typed text survive closing/reopening the Needs fix list", text_after_reopen == "ZZ draft fix -- survives reopen", text_after_reopen)

            # ---- reload: restored from localStorage, with a notice ----
            page.wait_for_function(
                "(mock) => { const raw = localStorage.getItem('mqa-unsaved-contractor-fix-' + encodeURIComponent(mock)); "
                "if (!raw) return false; return JSON.parse(raw).some(c => c.question === 'ZZ draft fix -- survives reopen'); }",
                arg=MOCK_NAME, timeout=10000,
            )
            page.reload()
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            page.evaluate("mockMode = true; openFixList();")
            page.wait_for_function("document.getElementById('fixListMockFilter').options.length > 1", timeout=15000)
            page.evaluate(
                "(m) => { document.getElementById('fixListMockFilter').value = m; renderFixList(); }", MOCK_NAME,
            )
            page.wait_for_function("document.querySelectorAll('.mqa-unsaved-badge').length === 1", timeout=15000)
            restored_text = page.evaluate('document.querySelector(\'[data-field="question"]\').value')
            check("the fix card's typed text is restored from localStorage after a reload", restored_text == "ZZ draft fix -- survives reopen", restored_text)
            check("a restored fix card shows the 'restored from a draft' notice", page.evaluate("!!document.querySelector('.q-just-added-note')"))

            # ---- double-click guard on the restored card's own Save button ----
            restored_id = page.evaluate("document.querySelector('.mqa-unsaved-badge').closest('.q-block').id.replace('fix-card-', '')")
            page.select_option(f'#fix-card-{restored_id} [data-field="correct_answer"]', "B")
            rows_before_save = run_on_server_loop(fetch_rows(server, MOCK_NAME))
            page.evaluate(f"document.getElementById('mqa-unsaved-fix-save-{restored_id}').click(); document.getElementById('mqa-unsaved-fix-save-{restored_id}').click();")
            page.wait_for_function(f"!document.getElementById('fix-card-{restored_id}')", timeout=25000)
            rows_after_save = run_on_server_loop(fetch_rows(server, MOCK_NAME))
            check("a fast double-click on the fix card's own Save button creates exactly one row", len(rows_after_save) == len(rows_before_save) + 1, (rows_before_save, rows_after_save))

            # ---- Remove on a freshly-inserted (never-saved) card: zero network calls ----
            # "above" the seed row (position 20) this time -- "below" (21) was already taken by
            # the previous step's real saved row.
            local_b = insert_unsaved("above")
            fill(local_b, "ZZ draft fix -- to be removed", "RM A", "RM B", "RM C", "RM D", "C")
            requests_during_remove = []
            page.on("request", lambda req: requests_during_remove.append(req.url) if "/admin/" in req.url or "/contractor/" in req.url else None)
            page.click(f'#fix-card-{local_b} button[onclick*="removeUnsavedFixCard"]')
            page.wait_for_function(f"!document.getElementById('fix-card-{local_b}')", timeout=5000)
            check("Remove made no API request", requests_during_remove == [], requests_during_remove)

            leftover_storage = page.evaluate(
                "Object.keys(localStorage).filter(k => k.startsWith('mqa-unsaved-contractor-fix-')).length"
            )
            check("no leftover localStorage draft once every unsaved fix card is saved/removed", leftover_storage == 0, leftover_storage)

            browser.close()
    finally:
        run_on_server_loop(cleanup_rows(server, MOCK_NAME))
        _stop_server(server, uv_server, thread, run_on_server_loop)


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

    print("# admin-pyq-preview.html review queue: insert-creates-no-row, occupied-position-at-save,")
    print("# filter-switch/rerender/reload survival, counter, Remove")
    test_admin_review_queue(server, sync_playwright)

    print("\n# contractor-pdf-review.html Needs fix queue: reopen/reload survival, counter,")
    print("# double-click guard, Remove")
    test_contractor_needs_fix_queue(server, sync_playwright)

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ok = main()
    sys.exit(0 if ok else 1)
