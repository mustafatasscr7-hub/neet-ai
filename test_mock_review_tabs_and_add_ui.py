"""Browser regression tests for the three mock-review changes built in this task:

1. Subject tabs (All Questions / Physics / Chemistry / Biology) above admin-pyq-preview.html's
   review queue once a mock is selected -- N/target + "- N approved" counts, active-tab state,
   filtering in mock_position order, live updates after add with no page reload.
2. "Add question above/below" present on every mock question card in every view, including a
   card that is currently open for editing (admin-pyq-preview.html's editFormHtml) and the
   contractor Needs-fix queue's always-editable cards.
3. Two consecutive adds (mock-question-add.js's fetch-by-id-after-add + persistent toast) --
   the first added card must still show its full content, unchanged, after a second add.

All three run against the real app and real Supabase, same CORS-free local-uvicorn technique
test_mock_question_add_ui.py uses. SKIPPED (exit 0) if playwright or real credentials are
missing. Makes no model call, logs no question text or secrets.

Run with: .venv/Scripts/python.exe test_mock_review_tabs_and_add_ui.py
"""
import asyncio
import os
import sys
import threading
import time
import uuid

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


async def _noop_embed(*args, **kwargs):
    pass


def add_request(server, mock_name, **over):
    base = dict(
        mock_name=mock_name, mock_position=1, question="Automated test question -- not real content",
        option_a="A", option_b="B", option_c="C", option_d="D", correct_answer="B",
    )
    base.update(over)
    return server.MockQuestionAddRequest(**base)


async def seed_row(server, mock_name, position, subject_review_status="pending", **over):
    body = add_request(server, mock_name, mock_position=position, **over)
    uploaded_by = "contractor" if over.get("_as_contractor") else "admin"
    r = await server._mock_question_add_row(body, uploaded_by=uploaded_by, default_uploader_name=(server.CONTRACTOR_UPLOADER_NAME if uploaded_by == "contractor" else None))
    if "created" not in r:
        raise RuntimeError(f"seed add at position {position} failed: {r}")
    row_id = r["created"]["id"]
    if subject_review_status != "pending":
        resp = await server.async_client.patch(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"eq.{row_id}"}, json={"review_status": subject_review_status},
        )
        resp.raise_for_status()
    return row_id


async def fetch_rows(server, mock_name):
    resp = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{mock_name}", "select": "id"},
    )
    resp.raise_for_status()
    return resp.json()


async def cleanup(server, mock_name, created_ids):
    if created_ids:
        resp = await server.async_client.delete(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"in.({','.join(created_ids)})"},
        )
        print(f"cleanup: deleted {len(created_ids)} test row(s) for {mock_name!r}, status {resp.status_code}")
    leftover = await fetch_rows(server, mock_name)
    check(f"no test rows left behind under {mock_name!r} after cleanup", leftover == [], leftover)


def _start_server(server, extra_routes):
    import uvicorn
    port = 8000 + (os.getpid() % 1000) + 19300 + (hash(threading.current_thread()) % 500)
    base = f"http://127.0.0.1:{port}"
    extra_routes(base)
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


def test_admin_tabs_and_sequential_adds(server, sync_playwright):
    from fastapi.responses import HTMLResponse, Response

    MOCK_NAME = f"ZZ AUTOTEST tabs-and-adds ({uuid.uuid4().hex[:8]}, safe to delete)"

    def routes(base):
        @server.app.get("/admin-pyq-preview.html")
        def _serve_admin_page():
            with open(os.path.join(HERE, "admin-pyq-preview.html"), "r", encoding="utf-8") as f:
                text = f.read()
            return HTMLResponse(text.replace(
                "const API_BASE = 'https://neet-ai-production.up.railway.app';", f"const API_BASE = '{base}';",
            ))

        @server.app.get("/mock-question-add.js")
        def _serve_mqa_js():
            with open(os.path.join(HERE, "mock-question-add.js"), "r", encoding="utf-8") as f:
                return Response(f.read(), media_type="application/javascript")

    base, uv_server, thread, run_on_server_loop = _start_server(server, routes)
    created_ids = []
    try:
        # 2 Physics (1 approved), 1 Chemistry -- enough to exercise N/target + "- N approved".
        async def _seed_three():
            return [
                await seed_row(server, MOCK_NAME, 1),
                await seed_row(server, MOCK_NAME, 2),
                await seed_row(server, MOCK_NAME, 46),
            ]
        seed_ids = run_on_server_loop(_seed_three())
        run_on_server_loop(server.async_client.patch(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"eq.{seed_ids[0]}"}, json={"review_status": "approved"},
        ))
        created_ids.extend(seed_ids)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            page.add_init_script(f"sessionStorage.setItem('admin_key', {server.ADMIN_PASSWORD!r});")
            page.goto(f"{base}/admin-pyq-preview.html")
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            page.wait_for_function("document.getElementById('resultCount').textContent !== ''", timeout=15000)
            page.evaluate(
                "(m) => { const sel = document.getElementById('filterMock'); const opt = document.createElement('option'); "
                "opt.value = m; opt.textContent = m; sel.appendChild(opt); sel.value = m; return goToMockScope(m, '', ''); }",
                MOCK_NAME,
            )
            page.wait_for_function("document.querySelectorAll('.question-card').length === 3", timeout=15000)

            # ---- subject tabs: counts, active state, filtering ----
            page.wait_for_function("document.querySelectorAll('.mock-subject-tab').length === 4", timeout=10000)
            tabs = page.evaluate("[...document.querySelectorAll('.mock-subject-tab')].map(b => b.textContent.trim())")
            check("four subject tabs rendered", len(tabs) == 4, tabs)
            check("Physics tab shows 2 / 45 added with 1 approved", "Physics 2 / 45 added" in tabs[1] and "1 approved" in tabs[1], tabs)
            check("Chemistry tab shows 1 / 45 added with 0 approved", "Chemistry 1 / 45 added" in tabs[2] and "0 approved" in tabs[2], tabs)
            check("Biology tab shows 0 / 90 added with 0 approved", "Biology 0 / 90 added" in tabs[3] and "0 approved" in tabs[3], tabs)
            check("All Questions tab is active by default", page.evaluate("document.querySelectorAll('.mock-subject-tab')[0].classList.contains('active')"))

            page.evaluate("[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).click()")
            page.wait_for_function("document.querySelectorAll('.question-card').length === 2", timeout=15000)
            page.wait_for_function(
                "[...document.querySelectorAll('.mock-subject-tab')].some(b => b.textContent.includes('Physics') && b.classList.contains('active'))",
                timeout=10000,
            )
            subjects_shown = page.evaluate(
                "[...document.querySelectorAll('.question-card .q-meta-primary')].map(m => m.textContent)"
            )
            check("Physics tab filters the list to only Physics cards", all("Physics" in s for s in subjects_shown), subjects_shown)
            check("clicking the Physics tab marks it active and clears All Questions",
                  not page.evaluate("document.querySelectorAll('.mock-subject-tab')[0].classList.contains('active')"))

            # ---- two consecutive adds: full content survives, in order, counts update live ----
            # Deferred-save flow: the picker only ever inserts an unsaved, client-only card
            # (no DB row, no toast) -- Save lives on the card itself, and a successful save opens
            # it for editing (startEdit), same as the old immediate-save flow already did.
            def insert_fill_save(question, a, b, c, d, answer, neighbor_position=None, scope_card_id=None):
                known_ids = page.evaluate("[...document.querySelectorAll('.q-admin-id')].map(e => e.textContent)")
                if scope_card_id:
                    page.evaluate(
                        "(cardId) => { const btn = [...document.querySelectorAll(`#q-card-${cardId} .mqa-add-btn`)].find(b => b.textContent.includes('below')); btn.click(); }",
                        scope_card_id,
                    )
                else:
                    page.evaluate(
                        "(pos) => { const btn = [...document.querySelectorAll('.mqa-add-btn')].find(b => b.textContent.includes('below') && b.dataset.position === pos); btn.click(); }",
                        neighbor_position,
                    )
                page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
                page.wait_for_function("document.getElementById('mqaPositionHint').textContent !== 'Checking positions...'", timeout=10000)
                page.click("#mqaInsert")
                page.wait_for_selector("#mqaOverlay", state="hidden", timeout=5000)
                page.wait_for_selector(".q-just-added-flash", timeout=10000)
                local_id = page.evaluate("(() => { const f = document.querySelector('.q-just-added-flash'); return f ? f.id.replace('q-card-', '') : null; })()")
                sel = f"#q-card-{local_id}"
                page.fill(f'{sel} [data-field="question"]', question)
                page.fill(f'{sel} [data-field="option_a"]', a)
                page.fill(f'{sel} [data-field="option_b"]', b)
                page.fill(f'{sel} [data-field="option_c"]', c)
                page.fill(f'{sel} [data-field="option_d"]', d)
                page.select_option(f'{sel} [data-field="correct_answer"]', answer)
                page.click(f"#mqa-unsaved-save-{local_id}")
                page.wait_for_function(f"!document.getElementById('q-card-{local_id}')", timeout=25000)
                page.wait_for_function(
                    "(known) => [...document.querySelectorAll('.q-admin-id')].some(e => !known.includes(e.textContent))",
                    arg=known_ids, timeout=25000,
                )
                now_ids = page.evaluate("[...document.querySelectorAll('.q-admin-id')].map(e => e.textContent)")
                return [i for i in now_ids if i not in known_ids][0]

            a_id = insert_fill_save("Sequential add A -- full text check", "A opt A", "A opt B", "A opt C", "A opt D", "B", neighbor_position="2")
            page.wait_for_function("document.querySelectorAll('.question-card').length === 3", timeout=25000)
            created_ids.append(a_id)
            check("A has its own Add question below button while in edit mode (Change 2)",
                  page.evaluate(f"!!document.getElementById('q-card-{a_id}').querySelector('.mqa-add-btn')"))
            check("A opens in edit mode right after its own save (q-save-btn present)",
                  page.evaluate(f"!!document.getElementById('q-card-{a_id}').querySelector('.q-save-btn')"))
            page.wait_for_function(
                "[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).textContent.includes('3 / 45 added')",
                timeout=10000,
            )
            check("tab counts updated live after adding A, no reload", True)

            b_id = insert_fill_save("Sequential add B -- full text check", "B opt A", "B opt B", "B opt C", "B opt D", "A", scope_card_id=a_id)
            page.wait_for_function("document.querySelectorAll('.question-card').length === 4", timeout=25000)
            created_ids.append(b_id)

            a_after = page.evaluate(f"[...document.querySelectorAll('#q-card-{a_id} textarea')].map(t => t.value)")
            check("A's question/options/answer are all still present, unchanged, after B is added",
                  a_after and a_after[0] == "Sequential add A -- full text check" and a_after[1:5] == ["A opt A", "A opt B", "A opt C", "A opt D"],
                  a_after)
            b_after = page.evaluate(f"[...document.querySelectorAll('#q-card-{b_id} textarea')].map(t => t.value)")
            check("B's own question/options/answer are present right after its own add",
                  b_after and b_after[0] == "Sequential add B -- full text check" and b_after[1:5] == ["B opt A", "B opt B", "B opt C", "B opt D"],
                  b_after)
            positions = page.evaluate("[...document.querySelectorAll('.question-card .q-admin-id')].map(e => e.textContent)")
            check("A appears before B in the list (position order)", positions.index(a_id) < positions.index(b_id), positions)
            page.wait_for_function(
                "[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).textContent.includes('4 / 45 added')",
                timeout=10000,
            )
            check("tab counts reflect both adds live, no reload", True)

            browser.close()
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME, created_ids))
        _stop_server(server, uv_server, thread, run_on_server_loop)


def test_add_buttons_every_status_and_view(server, sync_playwright):
    from fastapi.responses import HTMLResponse, Response

    MOCK_NAME = f"ZZ AUTOTEST add-btn-coverage ({uuid.uuid4().hex[:8]}, safe to delete)"
    STATUSES = ["pending", "needs_fix", "approved", "rejected"]

    def routes(base):
        @server.app.get("/admin-pyq-preview.html")
        def _serve_admin_page():
            with open(os.path.join(HERE, "admin-pyq-preview.html"), "r", encoding="utf-8") as f:
                text = f.read()
            return HTMLResponse(text.replace(
                "const API_BASE = 'https://neet-ai-production.up.railway.app';", f"const API_BASE = '{base}';",
            ))

        @server.app.get("/contractor-pdf-review.html")
        def _serve_contractor_page():
            with open(os.path.join(HERE, "contractor-pdf-review.html"), "r", encoding="utf-8") as f:
                text = f.read()
            return HTMLResponse(text.replace("const API_BASE = '/api';", "const API_BASE = '';"))

        @server.app.get("/mock-question-add.js")
        def _serve_mqa_js():
            with open(os.path.join(HERE, "mock-question-add.js"), "r", encoding="utf-8") as f:
                return Response(f.read(), media_type="application/javascript")

        for name, media in [("confirm-modal.js", "application/javascript"), ("math-format.js", "application/javascript"), ("scrollbar.css", "text/css")]:
            path = os.path.join(HERE, name)
            if os.path.exists(path):
                def _make(path=path, media=media):
                    def _serve():
                        with open(path, "r", encoding="utf-8") as f:
                            return Response(f.read(), media_type=media)
                    return _serve
                server.app.add_api_route("/" + name, _make(), methods=["GET"])

    base, uv_server, thread, run_on_server_loop = _start_server(server, routes)
    created_ids = []
    try:
        server.CONTRACTOR_PDF_KEY = server.CONTRACTOR_PDF_KEY or "zz-test-contractor-key-" + uuid.uuid4().hex[:8]

        async def _seed_all_statuses():
            out = []
            for i, status in enumerate(STATUSES):
                out.append(await seed_row(server, MOCK_NAME, i + 1, subject_review_status=status))
            return out
        ids = run_on_server_loop(_seed_all_statuses())
        created_ids.extend(ids)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # ---- admin-pyq-preview.html: every status filter, plain view and edit-mode view ----
            admin_page = browser.new_context(color_scheme="dark").new_page()
            admin_page.add_init_script(f"sessionStorage.setItem('admin_key', {server.ADMIN_PASSWORD!r});")
            admin_page.goto(f"{base}/admin-pyq-preview.html")
            admin_page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            admin_page.wait_for_function("document.getElementById('resultCount').textContent !== ''", timeout=15000)
            for status in STATUSES:
                admin_page.evaluate(
                    "(args) => { const sel = document.getElementById('filterMock'); if (![...sel.options].some(o => o.value === args.m)) { const opt = document.createElement('option'); opt.value = args.m; opt.textContent = args.m; sel.appendChild(opt); } return goToMockScope(args.m, '', args.s); }",
                    {"m": MOCK_NAME, "s": status},
                )
                admin_page.wait_for_function("document.querySelectorAll('.question-card').length === 1", timeout=15000)
                count = admin_page.evaluate("document.querySelectorAll('.mqa-add-btn').length")
                check(f"admin plain-card view: add buttons present for status={status}", count == 2, count)

            # Now force one of them into edit mode and confirm the buttons survive there too.
            admin_page.evaluate(
                "(m) => { const sel = document.getElementById('filterMock'); sel.value = m; return goToMockScope(m, '', 'pending'); }",
                MOCK_NAME,
            )
            admin_page.wait_for_function("document.querySelectorAll('.question-card').length === 1", timeout=15000)
            admin_page.evaluate("document.querySelector('.q-edit-btn').click()")
            admin_page.wait_for_function("!!document.querySelector('.q-save-btn')", timeout=10000)
            count_edit = admin_page.evaluate("document.querySelectorAll('.mqa-add-btn').length")
            check("admin edit-mode card still has add buttons (Change 2's confirmed gap, now fixed)", count_edit == 2, count_edit)

            # ---- contractor-pdf-review.html: Needs fix queue (always-editable cards) ----
            contractor_page = browser.new_context(color_scheme="dark").new_page()
            contractor_page.add_init_script(f"sessionStorage.setItem('admin_key', {server.CONTRACTOR_PDF_KEY!r});")
            contractor_page.goto(f"{base}/contractor-pdf-review.html")
            contractor_page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            contractor_page.evaluate("mockMode = true")
            contractor_page.evaluate("openFixList()")
            contractor_page.wait_for_function("document.getElementById('fixListMockFilter').options.length > 1", timeout=15000)
            contractor_page.evaluate(
                "(m) => { document.getElementById('fixListMockFilter').value = m; renderFixList(); }", MOCK_NAME,
            )
            contractor_page.wait_for_function("document.querySelectorAll('.q-block').length === 1", timeout=15000)
            count_fix = contractor_page.evaluate("document.querySelectorAll('.mqa-add-btn').length")
            check("contractor Needs-fix card has add buttons (needs_fix status, contractor view)", count_fix == 2, count_fix)

            browser.close()
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME, created_ids))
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

    print("# Subject tabs + two consecutive adds (admin-pyq-preview.html)")
    test_admin_tabs_and_sequential_adds(server, sync_playwright)

    print("\n# Add question above/below present on every status/view (admin + contractor)")
    test_add_buttons_every_status_and_view(server, sync_playwright)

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
