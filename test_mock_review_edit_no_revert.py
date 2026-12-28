"""Regression test for the mock-review data-loss bug reported live: an admin/contractor edits a
scanned mock-exam question's text/options/answer/chapter on admin-pdf-review.html or
contractor-pdf-review.html, and the edit later "reverts" to the original scanned text.

Root cause: renderAllBlocks() rebuilds every visible card's HTML straight from the in-memory
blocks[] array. Text/option/answer/chapter/checkbox fields live ONLY in the DOM (see
readBlockFromDom's own comment) and are never written back into blocks[] -- so any action that
calls a full renderAllBlocks() while another card has an edit sitting in the DOM (switching a mock
subject tab, removing a different block, adding a manual question) silently redraws that card from
the stale blocks[] entry, discarding the edit with no error and no save involved. The fix makes
renderAllBlocks() merge each visible card's live DOM values back into blocks[] before tearing the
DOM down, so a re-render can never lose what's on screen.

This drives both real pages with Playwright against the real app and real Supabase (same CORS-free
local-uvicorn technique as test_pdf_review_mock_tabs_and_add.py) -- "already scanned" blocks are
injected directly into the page's own `blocks` array instead of running a real PDF scan, so this
makes no model call. Every test pyq row is deleted during cleanup, which also verifies zero are
left behind under this run's mock_name. SKIPPED (exit 0) if playwright or real credentials are
missing. Logs no question text or secrets.

Run with: .venv/Scripts/python.exe test_mock_review_edit_no_revert.py
"""
import asyncio
import os
import sys
import threading
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

MOCK_NAME = "ZZ Test Revert"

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


async def fetch_rows(server, mock_name, select="id,question,option_a,option_b,option_c,option_d,correct_answer,chapter,mock_position,subject"):
    resp = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{mock_name}", "select": select},
    )
    resp.raise_for_status()
    return resp.json()


async def simulate_server_restart(server):
    """Closes and recreates server.async_client exactly as a real process restart would (see
    server.py's own lifespan handler) -- proves a saved row's persistence never depended on the
    old process's own connection/state, only on Supabase itself, which a restart never touches."""
    await server.async_client.aclose()
    server.async_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=300, max_keepalive_connections=100, keepalive_expiry=30),
        timeout=httpx.Timeout(connect=5, read=60, write=30, pool=10),
    )


async def cleanup(server, mock_name):
    rows = await fetch_rows(server, mock_name, select="id")
    ids = [str(r["id"]) for r in rows]
    if ids:
        resp = await server.async_client.delete(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"in.({','.join(ids)})"},
        )
        print(f"cleanup: deleted {len(ids)} test row(s) for {mock_name!r}, status {resp.status_code}")
    leftover = await fetch_rows(server, mock_name, select="id")
    check(f"no test rows left behind under {mock_name!r} after cleanup", leftover == [], leftover)


def _start_server(server):
    # One shared server for both pages in this one process. server.py's own startup lifespan
    # does a one-shot OpenAI "warmup" call through a module-level client whose underlying
    # connection gets bound to whichever event loop is running when it first fires -- starting a
    # SECOND independent uvicorn instance (its own new event loop) in the same process later found
    # that warmup call hanging forever against the first loop's now-closed connection. One server
    # for the whole test run avoids ever needing a second lifespan startup.
    import uvicorn
    from fastapi.responses import HTMLResponse, Response

    port = 8000 + (os.getpid() % 1000) + 28700
    base = f"http://127.0.0.1:{port}"

    for page_filename in ("admin-pdf-review.html", "contractor-pdf-review.html"):
        def _make_page(page_filename=page_filename):
            def _serve():
                with open(os.path.join(HERE, page_filename), "r", encoding="utf-8") as f:
                    text = f.read()
                # admin-pdf-review.html hardcodes the Railway URL; contractor-pdf-review.html
                # instead points at '/api' for its own vercel.json same-origin rewrite in
                # production -- only one of these two replacements ever actually matches.
                text = text.replace("const API_BASE = 'https://neet-ai-production.up.railway.app';", f"const API_BASE = '{base}';")
                text = text.replace("const API_BASE = '/api';", f"const API_BASE = '{base}';")
                return HTMLResponse(text)
            return _serve
        server.app.add_api_route("/" + page_filename, _make_page(), methods=["GET"])

    text_assets = [("mock-question-add.js", "application/javascript"), ("confirm-modal.js", "application/javascript"),
                   ("math-format.js", "application/javascript"), ("assets/logo.svg", "image/svg+xml"),
                   ("scrollbar.css", "text/css")]
    binary_assets = [("assets/favicon.ico", "image/x-icon"), ("assets/apple-touch-icon.png", "image/png")]
    for name, media in text_assets:
        path = os.path.join(HERE, name)

        def _make_text(path=path, media=media):
            def _serve():
                with open(path, "r", encoding="utf-8") as f:
                    return Response(f.read(), media_type=media)
            return _serve
        server.app.add_api_route("/" + name, _make_text(), methods=["GET"])
    for name, media in binary_assets:
        path = os.path.join(HERE, name)

        def _make_binary(path=path, media=media):
            def _serve():
                with open(path, "rb") as f:
                    return Response(f.read(), media_type=media)
            return _serve
        server.app.add_api_route("/" + name, _make_binary(), methods=["GET"])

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


# Stands in for a real PDF scan result -- the shape admin/contractor-pdf-review.html's own scanPdf()
# produces for a mock-mode question, minus fields this test doesn't touch.
_INJECT_BLOCK_JS = """
(b) => {
  blocks.push(Object.assign({
    option_a_diagram_url: null, option_b_diagram_url: null, option_c_diagram_url: null, option_d_diagram_url: null,
    year: null, class_: null, source_tag: null, source_page: null, display_number: null,
    needs_review: false, review_reason: null, crop_image_b64: null, model_read: false,
    question_type: 'mcq', has_diagram: false, diagram_url: null, savePending: false
  }, b));
}
"""

ORIGINAL_P1 = dict(
    id="p1", question="Original scanned Physics text, not yet edited", option_a="orig a", option_b="orig b",
    option_c="orig c", option_d="orig d", correct_answer="a", subject="Physics", mock_position=11,
    chapter=None, saved=False,
)
ORIGINAL_C1 = dict(
    id="c1", question="Original scanned Chemistry text", option_a="x", option_b="y", option_c="z", option_d="w",
    correct_answer="c", subject="Chemistry", mock_position=61, chapter=None, saved=False,
)
EDITED = dict(
    question="Corrected Physics text after review -- was garbled by the scan", option_a="edited a",
    option_b="edited b", option_c="edited c", option_d="edited d", correct_answer="d",
)


def _edit_p1_fields(page, chapter_value):
    page.fill("#q-text-p1", EDITED["question"])
    page.fill("#opt-a-p1", EDITED["option_a"])
    page.fill("#opt-b-p1", EDITED["option_b"])
    page.fill("#opt-c-p1", EDITED["option_c"])
    page.fill("#opt-d-p1", EDITED["option_d"])
    page.fill("#ans-p1", EDITED["correct_answer"])
    page.select_option("#chapter-p1", chapter_value)


def test_admin_edit_survives_tab_switch_and_persists(server, sync_playwright, base, run_on_server_loop):
    try:
        run_on_server_loop(cleanup(server, MOCK_NAME))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            console_errors = []
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: console_errors.append(str(exc)))

            page.add_init_script(f"sessionStorage.setItem('admin_key', {server.ADMIN_PASSWORD!r});")
            page.goto(f"{base}/admin-pdf-review.html")
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)

            page.evaluate(
                "(m) => { mockMode = true; currentMockName = m; document.getElementById('mockNameInput').value = m; "
                "blocks = []; document.getElementById('summaryBar').style.display = 'flex'; }",
                MOCK_NAME,
            )
            page.evaluate(_INJECT_BLOCK_JS, ORIGINAL_P1)
            page.evaluate(_INJECT_BLOCK_JS, ORIGINAL_C1)
            page.evaluate("renderAllBlocks(); refreshMockReviewStatus();")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 2", timeout=10000)
            page.wait_for_function("document.querySelectorAll('.mock-subject-tab').length === 4", timeout=10000)

            chapter_value = page.evaluate("document.getElementById('chapter-p1').options[1].value")

            # ---- edit Physics question p1, but do not save yet ----
            _edit_p1_fields(page, chapter_value)
            page.check("#hasdiagram-p1")

            check("hasUnsavedEdits() is true right after typing an edit, before any save",
                  page.evaluate("window.__test.hasUnsavedEdits()") is True)

            # ---- switch to Chemistry tab, then back to All Questions: this is the exact trigger
            # that reverted edits live -- each tab click calls a full renderAllBlocks() ----
            page.evaluate("[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Chemistry')).click()")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 1", timeout=10000)
            page.evaluate("[...document.querySelectorAll('.mock-subject-tab')][0].click()")  # All Questions
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 2", timeout=10000)

            after_switch = page.evaluate(
                "() => ({ q: document.getElementById('q-text-p1').value, a: document.getElementById('opt-a-p1').value, "
                "b: document.getElementById('opt-b-p1').value, c: document.getElementById('opt-c-p1').value, "
                "d: document.getElementById('opt-d-p1').value, ans: document.getElementById('ans-p1').value, "
                "ch: document.getElementById('chapter-p1').value, hd: document.getElementById('hasdiagram-p1').checked })"
            )
            check("question text survives a subject-tab switch (not reverted to the original scanned text)",
                  after_switch["q"] == EDITED["question"], after_switch["q"])
            check("option A survives a subject-tab switch", after_switch["a"] == EDITED["option_a"], after_switch["a"])
            check("option D survives a subject-tab switch", after_switch["d"] == EDITED["option_d"], after_switch["d"])
            check("answer survives a subject-tab switch", after_switch["ans"] == EDITED["correct_answer"], after_switch["ans"])
            check("chapter survives a subject-tab switch", after_switch["ch"] == chapter_value, (after_switch["ch"], chapter_value))
            check("has-diagram checkbox survives a subject-tab switch", after_switch["hd"] is True, after_switch["hd"])

            # ---- a background status poll (the same one scheduleMockReviewStatusRefresh fires on
            # a timer in the real page) only re-renders the tab bar, never the question list -- an
            # edit sitting in the DOM must survive it untouched ----
            page.evaluate("refreshMockReviewStatus()")
            page.wait_for_timeout(500)
            after_poll = page.evaluate("() => document.getElementById('q-text-p1').value")
            check("question text survives a background status-poll refresh", after_poll == EDITED["question"], after_poll)

            # ---- also confirm the fix holds for the other two renderAllBlocks() call sites a
            # reviewer can hit mid-edit: removing a different block, and adding a manual question ----
            page.evaluate(
                "() => { window.__origConfirm = showConfirmModal; showConfirmModal = async () => true; }"
            )
            page.evaluate("document.getElementById('block-c1').querySelector('button.danger-link[onclick*=\"removeBlock\"]').click()")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 1", timeout=10000)
            after_remove = page.evaluate("() => document.getElementById('q-text-p1').value")
            check("question text survives removing a different block", after_remove == EDITED["question"], after_remove)

            page.evaluate("addMissedQuestion()")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 2", timeout=10000)
            after_add = page.evaluate("() => document.getElementById('q-text-p1').value")
            check("question text survives adding a manual question", after_add == EDITED["question"], after_add)

            # ---- now actually save p1, and verify the database holds the EDITED values ----
            page.click("#save-btn-p1")
            page.wait_for_function("document.getElementById('save-btn-p1').textContent === 'Saved'", timeout=15000)
            badge_text = page.evaluate("document.getElementById('saved-badge-p1').textContent")
            check('saved badge shows "Saved at HH:MM"', badge_text.startswith("Saved at ") and ":" in badge_text, badge_text)
            check("hasUnsavedEdits() is false once the only edited block is saved",
                  page.evaluate("window.__test.hasUnsavedEdits()") is False)

            console_errors_relevant = [e for e in console_errors if "favicon" not in e and "apple-touch-icon" not in e]
            check("no unexpected console errors during the whole flow", console_errors_relevant == [], console_errors_relevant)

            browser.close()

        # Simulated server restart: the saved row must still be there and unchanged when read
        # through a brand-new connection, exactly as a real Railway restart/redeploy would see it.
        run_on_server_loop(simulate_server_restart(server))
        db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
        check("exactly one real row saved for this mock, surviving a simulated server restart", len(db_rows) == 1, db_rows)
        if db_rows:
            row = db_rows[0]
            check("database row holds the EDITED question text, not the original scanned text",
                  row["question"] == EDITED["question"], row["question"])
            check("database row holds the EDITED option A", row["option_a"] == EDITED["option_a"], row["option_a"])
            check("database row holds the EDITED option D", row["option_d"] == EDITED["option_d"], row["option_d"])
            check("database row holds the EDITED answer", row["correct_answer"] == EDITED["correct_answer"], row["correct_answer"])
            check("database row holds the chapter picked after the edit", row["chapter"] == chapter_value, (row["chapter"], chapter_value))
            check("database row kept its subject/position", row["subject"] == "Physics" and row["mock_position"] == 11, row)
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME))


def test_contractor_edit_survives_rerender(server, sync_playwright, base, run_on_server_loop):
    try:
        run_on_server_loop(cleanup(server, MOCK_NAME))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            console_errors = []
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: console_errors.append(str(exc)))

            # No CONTRACTOR_PDF_KEY may be configured locally -- ADMIN_PASSWORD always resolves to
            # the admin role too (see verify_admin_or_contractor_pdf's own docstring), which is fine
            # here: this test is about the client-side render bug, which isn't role-gated.
            page.add_init_script(f"sessionStorage.setItem('admin_key', {server.ADMIN_PASSWORD!r});")
            page.goto(f"{base}/contractor-pdf-review.html")
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)

            page.evaluate(
                "(m) => { mockMode = true; currentMockName = m; "
                "blocks = []; document.getElementById('summaryBar').style.display = 'flex'; }",
                MOCK_NAME,
            )
            p1 = dict(ORIGINAL_P1, mock_position=12)
            c1 = dict(ORIGINAL_C1, mock_position=62)
            page.evaluate(_INJECT_BLOCK_JS, p1)
            page.evaluate(_INJECT_BLOCK_JS, c1)
            page.evaluate("renderAllBlocks();")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 2", timeout=10000)

            chapter_value = page.evaluate("document.getElementById('chapter-p1').options[1].value")
            _edit_p1_fields(page, chapter_value)

            # contractor-pdf-review.html has no mock subject tabs -- use the two other real
            # renderAllBlocks() triggers instead (adding a manual question, removing a block).
            page.evaluate("addMissedQuestion()")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 3", timeout=10000)
            after_add = page.evaluate("() => document.getElementById('q-text-p1').value")
            check("contractor page: question text survives adding a manual question", after_add == EDITED["question"], after_add)

            page.evaluate("() => { showConfirmModal = async () => true; }")
            page.evaluate("document.getElementById('block-c1').querySelector('button.danger-link[onclick*=\"removeBlock\"]').click()")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 2", timeout=10000)
            after_remove = page.evaluate("() => document.getElementById('q-text-p1').value")
            check("contractor page: question text survives removing a different block", after_remove == EDITED["question"], after_remove)

            page.click("#save-btn-p1")
            page.wait_for_function("document.getElementById('save-btn-p1').textContent === 'Saved'", timeout=15000)
            badge_text = page.evaluate("document.getElementById('saved-badge-p1').textContent")
            check('contractor page: saved badge shows "Saved at HH:MM"', badge_text.startswith("Saved at ") and ":" in badge_text, badge_text)

            console_errors_relevant = [e for e in console_errors if "favicon" not in e and "apple-touch-icon" not in e]
            check("contractor page: no unexpected console errors", console_errors_relevant == [], console_errors_relevant)

            browser.close()

        # Simulated server restart, same as the admin flow above.
        run_on_server_loop(simulate_server_restart(server))
        db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
        check("contractor page: exactly one real row saved, surviving a simulated server restart", len(db_rows) == 1, db_rows)
        if db_rows:
            row = db_rows[0]
            check("contractor page: database row holds the EDITED question text", row["question"] == EDITED["question"], row["question"])
            check("contractor page: database row holds the EDITED answer", row["correct_answer"] == EDITED["correct_answer"], row["correct_answer"])
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME))


def test_two_sessions_same_mock_no_interference(server, sync_playwright, base, run_on_server_loop):
    """Two separate browser sessions (separate contexts, no shared JS state) reviewing the same
    mock at once, each editing and saving a different position. Neither session's blocks[] is
    shared with the other -- the only shared resource is the database -- so this proves the save
    path itself has no cross-session interference (no update/overwrite of the other's row)."""
    try:
        run_on_server_loop(cleanup(server, MOCK_NAME))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            pages = []
            for ctx_subject, position, text in (("Physics", 21, "Session A edited this Physics question"),
                                                  ("Chemistry", 71, "Session B edited this Chemistry question")):
                context = browser.new_context(color_scheme="dark")
                page = context.new_page()
                page.add_init_script(f"sessionStorage.setItem('admin_key', {server.ADMIN_PASSWORD!r});")
                page.goto(f"{base}/admin-pdf-review.html")
                page.wait_for_selector("#dashboard", state="visible", timeout=15000)
                page.evaluate(
                    "(m) => { mockMode = true; currentMockName = m; document.getElementById('mockNameInput').value = m; "
                    "blocks = []; document.getElementById('summaryBar').style.display = 'flex'; }",
                    MOCK_NAME,
                )
                block = dict(ORIGINAL_P1, id="s", subject=ctx_subject, mock_position=position, question=f"Original {ctx_subject} text")
                page.evaluate(_INJECT_BLOCK_JS, block)
                page.evaluate("renderAllBlocks();")
                page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 1", timeout=10000)
                page.fill("#q-text-s", text)
                pages.append((page, position, text))

            # Save both sessions' edits back to back -- each is an independent POST to a different
            # mock_position, so there is no real race to synchronize beyond issuing both saves.
            for page, position, text in pages:
                page.click("#save-btn-s")
                page.wait_for_function("document.getElementById('save-btn-s').textContent === 'Saved'", timeout=15000)

            browser.close()

        db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
        check("both sessions' rows are present (2 rows, one per session)", len(db_rows) == 2, db_rows)
        by_position = {r["mock_position"]: r for r in db_rows}
        for _, position, text in pages:
            row = by_position.get(position)
            check(f"session's own row at position {position} holds its own edited text, not the other session's",
                  row is not None and row["question"] == text, row)
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME))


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

    async def _noop_embed(*args, **kwargs):
        pass
    server._embed_pyq_row_background = _noop_embed

    # contractor-pdf-review.html's login gate and its own needs-fix list are guarded by
    # verify_contractor_pdf_review, which checks ONLY CONTRACTOR_PDF_KEY -- never ADMIN_PASSWORD,
    # by design (a real, independent credential, see that function's own docstring). A local dev
    # .env commonly has no CONTRACTOR_PDF_KEY set at all, which would 401 every contractor-page
    # login here regardless of which real key is used. This test is about the client-side render
    # bug, not about auth, so it borrows ADMIN_PASSWORD as a stand-in contractor key for the
    # lifetime of this process only -- never written to .env, never touches the real credential.
    if not server.CONTRACTOR_PDF_KEY:
        server.CONTRACTOR_PDF_KEY = server.ADMIN_PASSWORD

    base, uv_server, thread, run_on_server_loop = _start_server(server)
    try:
        print("-- admin-pdf-review.html --")
        test_admin_edit_survives_tab_switch_and_persists(server, sync_playwright, base, run_on_server_loop)
        print("-- contractor-pdf-review.html --")
        test_contractor_edit_survives_rerender(server, sync_playwright, base, run_on_server_loop)
        print("-- two concurrent sessions, same mock --")
        test_two_sessions_same_mock_no_interference(server, sync_playwright, base, run_on_server_loop)
    finally:
        _stop_server(server, uv_server, thread, run_on_server_loop)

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
