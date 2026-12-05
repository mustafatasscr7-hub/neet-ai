"""Browser regression test for the "Remove doesn't delete the database row" bug fix on
admin-pdf-review.html: clicking Remove on a saved mock-question card must permanently delete the
real row (through /admin/pyq-delete), refresh the subject tab's live count with no reload needed,
and a reload afterward must show the same number. Also checks an unsaved (never-saved) card's
Remove still makes no network call and the confirm wording differs (no "permanently"/"database").

Runs against the real app and real Supabase, the same CORS-free local-uvicorn technique
test_pdf_review_mock_tabs_and_add.py already uses. SKIPPED (exit 0) if playwright or real
credentials are missing. Makes no model call, logs no question text or secrets.

Run with: .venv/Scripts/python.exe test_mock_remove_delete_ui.py
"""
import asyncio
import io
import os
import sys
import threading
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

MOCK_NAME = "ZZ Test Remove"

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


async def _noop_embed(*args, **kwargs):
    pass


def add_request(server, **over):
    base = dict(
        mock_name=MOCK_NAME, mock_position=1, question="Automated test question -- not real content",
        option_a="A", option_b="B", option_c="C", option_d="D", correct_answer="B",
    )
    base.update(over)
    return server.MockQuestionAddRequest(**base)


async def seed_row(server, position, review_status="pending"):
    r = await server.admin_mock_question_add(add_request(server, mock_position=position), _=None)
    if "created" not in r:
        raise RuntimeError(f"seed add at position {position} failed: {r}")
    row_id = r["created"]["id"]
    if review_status != "pending":
        resp = await server.async_client.patch(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"eq.{row_id}"}, json={"review_status": review_status},
        )
        resp.raise_for_status()
    return row_id


async def fetch_rows(server):
    resp = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{MOCK_NAME}", "select": "id"},
    )
    resp.raise_for_status()
    return resp.json()


async def cleanup(server):
    rows = await fetch_rows(server)
    ids = [str(r["id"]) for r in rows]
    if ids:
        resp = await server.async_client.delete(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"in.({','.join(ids)})"},
        )
        print(f"cleanup: deleted {len(ids)} test row(s), status {resp.status_code}")
    leftover = await fetch_rows(server)
    check("no test rows left behind under this mock_name after cleanup", leftover == [], leftover)


_INJECT_BLOCK_JS = """
(b) => {
  blocks.push(Object.assign({
    option_a_diagram_url: null, option_b_diagram_url: null, option_c_diagram_url: null, option_d_diagram_url: null,
    year: null, class_: null, chapter: null, source_tag: null, source_page: null, display_number: null,
    needs_review: false, review_reason: null, crop_image_b64: null, model_read: false,
    question_type: 'mcq', has_diagram: false, diagram_url: null, savePending: false
  }, b));
}
"""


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

    from fastapi.responses import HTMLResponse, Response

    port = 8000 + (os.getpid() % 1000) + 24700
    base = f"http://127.0.0.1:{port}"

    @server.app.get("/admin-pdf-review.html")
    def _serve_admin_page():
        with open(os.path.join(HERE, "admin-pdf-review.html"), "r", encoding="utf-8") as f:
            text = f.read()
        return HTMLResponse(text.replace(
            "const API_BASE = 'https://neet-ai-production.up.railway.app';", f"const API_BASE = '{base}';",
        ))

    for name, media in [("mock-question-add.js", "application/javascript"), ("confirm-modal.js", "application/javascript"),
                         ("math-format.js", "application/javascript"), ("assets/logo.svg", "image/svg+xml")]:
        path = os.path.join(HERE, name)

        def _make(path=path, media=media):
            def _serve():
                with open(path, "r", encoding="utf-8") as f:
                    return Response(f.read(), media_type=media)
            return _serve
        server.app.add_api_route("/" + name, _make(), methods=["GET"])
    for name, media in [("assets/favicon.ico", "image/x-icon"), ("assets/apple-touch-icon.png", "image/png")]:
        path = os.path.join(HERE, name)

        def _make_binary(path=path, media=media):
            def _serve():
                with open(path, "rb") as f:
                    return Response(f.read(), media_type=media)
            return _serve
        server.app.add_api_route("/" + name, _make_binary(), methods=["GET"])

    import uvicorn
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

    try:
        for _ in range(100):
            if uv_server.started:
                break
            time.sleep(0.1)
        check("local test server started", uv_server.started)

        run_on_server_loop(cleanup(server))  # defensive: clear any leftover under this fixed name first

        pos1_id = run_on_server_loop(seed_row(server, 1, review_status="approved"))
        pos2_id = run_on_server_loop(seed_row(server, 2))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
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
            page.evaluate(_INJECT_BLOCK_JS, {
                "id": "s1", "question": "Seed Physics 1", "option_a": "a1", "option_b": "b1", "option_c": "c1", "option_d": "d1",
                "correct_answer": "b", "subject": "Physics", "mock_position": 1, "saved": True, "dbId": pos1_id,
            })
            page.evaluate(_INJECT_BLOCK_JS, {
                "id": "s2", "question": "Seed Physics 2", "option_a": "a2", "option_b": "b2", "option_c": "c2", "option_d": "d2",
                "correct_answer": "b", "subject": "Physics", "mock_position": 2, "saved": True, "dbId": pos2_id,
            })
            page.evaluate("renderAllBlocks(); refreshMockReviewStatus();")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 2", timeout=10000)

            page.wait_for_function(
                "[...document.querySelectorAll('.mock-subject-tab')].some(b => b.textContent.includes('Physics'))",
                timeout=10000,
            )
            physics_tab = lambda: page.evaluate(
                "[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).textContent"
            )
            before_tab = physics_tab()
            check("tab label uses the new 'N / target added' wording", "2 / 45 added" in before_tab, before_tab)
            check("tab shows 1 approved before any removal", "1 approved" in before_tab, before_tab)

            # ---- Remove on the saved, not-yet-approved card (s2) must really delete it ----
            page.evaluate("document.getElementById('block-s2').querySelector('.danger-link[onclick*=\"removeBlock\"]').click()")
            page.wait_for_selector("#confirmModalOverlay", state="visible", timeout=5000)
            confirm_text = page.evaluate("document.querySelector('.confirm-modal-message').textContent")
            check("confirm text for a saved row mentions it's permanent", "permanent" in confirm_text.lower() or "cannot be undone" in confirm_text.lower(), confirm_text)
            check("confirm text mentions contractor pay", "pay" in confirm_text.lower(), confirm_text)
            page.click(".confirm-modal-ok")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 1", timeout=15000)

            db_rows = run_on_server_loop(fetch_rows(server))
            check("the removed row is actually gone from the real database", not any(r["id"] == pos2_id for r in db_rows), db_rows)
            check("the other (approved) row was untouched", any(r["id"] == pos1_id for r in db_rows), db_rows)

            page.wait_for_function(
                "[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).textContent.includes('1 / 45 added')",
                timeout=10000,
            )
            after_tab = physics_tab()
            check("tab count dropped to 1/45 with no page reload", "1 / 45 added" in after_tab, after_tab)
            check("approved count unchanged by the removal", "1 approved" in after_tab, after_tab)

            # ---- a reload shows the same numbers, server-side truth, not a stale client cache ----
            page.reload()
            page.wait_for_selector("#dashboard", state="visible", timeout=15000)
            page.evaluate(
                "(m) => { mockMode = true; currentMockName = m; document.getElementById('mockNameInput').value = m; refreshMockReviewStatus(); }",
                MOCK_NAME,
            )
            page.wait_for_function(
                "[...document.querySelectorAll('.mock-subject-tab')].some(b => b.textContent.includes('Physics') && b.textContent.includes('1 / 45 added'))",
                timeout=10000,
            )
            check("reload shows the same post-removal count", True)

            # ---- Remove on an unsaved (never-saved) card must stay client-only ----
            # blocks[] itself started empty again after the reload above (only the server-side
            # tab counts were re-checked, nothing re-injected the two seed cards) -- addMissedQuestion
            # is the only block on screen now, not a second one.
            page.evaluate("addMissedQuestion();")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 1", timeout=10000)
            unsaved_id = page.evaluate("blocks[blocks.length - 1].id")
            requests_during_remove = []
            page.on("request", lambda req: requests_during_remove.append(req.url))
            page.evaluate(f"document.getElementById('block-{unsaved_id}').querySelector('.danger-link[onclick*=\"removeBlock\"]').click()")
            page.wait_for_selector("#confirmModalOverlay", state="visible", timeout=5000)
            unsaved_confirm_text = page.evaluate("document.querySelector('.confirm-modal-message').textContent")
            check("confirm text for an unsaved card does not mention the database",
                  "database" not in unsaved_confirm_text.lower() and "permanent" not in unsaved_confirm_text.lower(), unsaved_confirm_text)
            page.click(".confirm-modal-ok")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 0", timeout=10000)
            api_calls = [u for u in requests_during_remove if u.startswith(base)]
            check("removing an unsaved card made no request to the app's own API", api_calls == [], api_calls)
            db_rows_after_unsaved_remove = run_on_server_loop(fetch_rows(server))
            check("removing an unsaved card created no new row and deleted no existing row",
                  len(db_rows_after_unsaved_remove) == 1 and db_rows_after_unsaved_remove[0]["id"] == pos1_id,
                  db_rows_after_unsaved_remove)

            browser.close()
    finally:
        run_on_server_loop(cleanup(server))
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
