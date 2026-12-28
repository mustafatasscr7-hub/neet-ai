"""Browser regression tests for the mock review features ported to admin-pdf-review.html (the
PDF scan review pipeline), reusing admin-pyq-preview.html's shared mock-question-add.js:

1. Subject tabs (All Questions / Physics / Chemistry / Biology) above the scanned-block list once
   a mock is selected -- N/target + "- N approved" counts, active-tab state, filtering to
   mock_position order, a "Missing positions" note, live updates after add with no page reload.
2. "Add question above/below" present on every scanned block card, saved or not yet saved.
3. Two consecutive adds (mock-question-add.js's fetch-by-id-after-add + persistent toast,
   inserted without a full re-render) -- the first added card, including its uploaded image, must
   still show its full content, unchanged, after a second add. A quick double click on Save must
   not create a duplicate row.

Runs against the real app and real Supabase, the same CORS-free local-uvicorn technique
test_mock_review_tabs_and_add_ui.py (admin-pyq-preview.html) already uses -- "already scanned"
blocks are injected directly into the page's own `blocks` array instead of running a real PDF
scan, so this makes no model call. One real image is uploaded to Supabase Storage to verify the
image survives a second add; it and every test pyq row are deleted during cleanup, which also
verifies zero of either are left behind. SKIPPED (exit 0) if playwright or real credentials are
missing. Logs no question text or secrets.

Run with: .venv/Scripts/python.exe test_pdf_review_mock_tabs_and_add.py
"""
import asyncio
import base64
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

MOCK_NAME = "ZZ Test PDF Review"
DIAGRAM_BUCKET = "Q-Daigrams-BIO"
# 1x1 transparent PNG -- smallest valid image this endpoint's extension/content-type check accepts.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)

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


async def seed_row(server, mock_name, position, review_status="pending", **over):
    body = add_request(server, mock_name, mock_position=position, **over)
    r = await server._mock_question_add_row(body, uploaded_by="admin", default_uploader_name=None)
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


async def fetch_rows(server, mock_name, select="id"):
    resp = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{mock_name}", "select": select},
    )
    resp.raise_for_status()
    return resp.json()


def _diagram_path(url):
    marker = f"/storage/v1/object/public/{DIAGRAM_BUCKET}/"
    if not url or marker not in url:
        return None
    return url.split(marker, 1)[1]


async def _delete_diagram(server, url):
    path = _diagram_path(url)
    if not path:
        return
    auth_headers = {"apikey": server.SUPABASE_SERVICE_KEY, "Authorization": f"Bearer {server.SUPABASE_SERVICE_KEY}"}
    resp = await server.async_client.delete(
        f"{server.SUPABASE_URL}/storage/v1/object/{DIAGRAM_BUCKET}/{path}", headers=auth_headers,
    )
    print(f"cleanup: deleted diagram storage object {path!r}, status {resp.status_code}")
    # The public URL sits behind a CDN that can still serve a cached 200 for a moment after a
    # real delete, so that's not a reliable "is it really gone" check -- list() queries the
    # bucket's own current state directly, no CDN involved.
    listing = await server.async_client.post(
        f"{server.SUPABASE_URL}/storage/v1/object/list/{DIAGRAM_BUCKET}", headers={**auth_headers, "Content-Type": "application/json"},
        json={"prefix": "", "search": path},
    )
    names = [o.get("name") for o in listing.json()] if listing.status_code < 400 else ["<list failed>"]
    check(f"diagram storage object {path!r} no longer listed in the bucket after delete", path not in names, names)


async def cleanup(server, mock_name):
    rows = await fetch_rows(server, mock_name, select="id,diagram_url")
    for r in rows:
        if r.get("diagram_url"):
            await _delete_diagram(server, r["diagram_url"])
    ids = [str(r["id"]) for r in rows]
    if ids:
        resp = await server.async_client.delete(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"in.({','.join(ids)})"},
        )
        print(f"cleanup: deleted {len(ids)} test row(s) for {mock_name!r}, status {resp.status_code}")
    leftover = await fetch_rows(server, mock_name)
    check(f"no test rows left behind under {mock_name!r} after cleanup", leftover == [], leftover)


def _start_server(server, extra_routes):
    import uvicorn
    port = 8000 + (os.getpid() % 1000) + 23100 + (hash(threading.current_thread()) % 500)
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


# Pushes one synthetic "already scanned" block into the page's own in-memory `blocks` array --
# the shape admin-pdf-review.html's real scanPdf() produces for a mock-mode question, minus every
# field this test doesn't touch. Stands in for a real PDF scan (no model call); the fields that
# matter here (subject, mock_position, saved) line up with the real DB rows seed_row() wrote, so
# mock-question-add.js's own "position already used" check sees the same truth the UI shows.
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


def _admin_pdf_review_routes(server):
    from fastapi.responses import HTMLResponse, Response

    def routes(base):
        @server.app.get("/admin-pdf-review.html")
        def _serve_admin_page():
            with open(os.path.join(HERE, "admin-pdf-review.html"), "r", encoding="utf-8") as f:
                text = f.read()
            return HTMLResponse(text.replace(
                "const API_BASE = 'https://neet-ai-production.up.railway.app';", f"const API_BASE = '{base}';",
            ))

        # Every other local, relative resource admin-pdf-review.html's <head>/<script> tags
        # reference -- in production these are served by Vercel's static hosting (API_BASE only
        # ever points at the Railway backend), so the local uvicorn instance needs its own routes
        # for them or the browser logs a 404 console error for each one.
        text_assets = [("mock-question-add.js", "application/javascript"), ("confirm-modal.js", "application/javascript"),
                        ("math-format.js", "application/javascript"), ("assets/logo.svg", "image/svg+xml")]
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

    return routes


def test_pdf_review_tabs_and_sequential_adds(server, sync_playwright):
    base, uv_server, thread, run_on_server_loop = _start_server(server, _admin_pdf_review_routes(server))
    try:
        # Defensive: a previous crashed run could have left rows behind under this fixed name
        # (unlike the uuid-suffixed names the other mock tests use, the task asks for this exact
        # mock_name) -- clear them before seeding so the position math below starts from a clean
        # slate.
        run_on_server_loop(cleanup(server, MOCK_NAME))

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
            check("no console errors on initial page load", console_errors == [], console_errors)

            # ---- enter mock mode, inject 3 "already scanned" blocks matching the seeded rows ----
            page.evaluate(
                "(m) => { mockMode = true; currentMockName = m; document.getElementById('mockNameInput').value = m; "
                "blocks = []; document.getElementById('summaryBar').style.display = 'flex'; }",
                MOCK_NAME,
            )
            page.evaluate(_INJECT_BLOCK_JS, {
                "id": "s1", "question": "Seed Physics 1", "option_a": "a1", "option_b": "b1", "option_c": "c1", "option_d": "d1",
                "correct_answer": "b", "subject": "Physics", "mock_position": 1, "saved": True,
            })
            page.evaluate(_INJECT_BLOCK_JS, {
                "id": "s2", "question": "Seed Physics 2", "option_a": "a2", "option_b": "b2", "option_c": "c2", "option_d": "d2",
                "correct_answer": "b", "subject": "Physics", "mock_position": 2, "saved": True,
            })
            page.evaluate(_INJECT_BLOCK_JS, {
                "id": "s3", "question": "Seed Chemistry 1", "option_a": "a3", "option_b": "b3", "option_c": "c3", "option_d": "d3",
                "correct_answer": "b", "subject": "Chemistry", "mock_position": 46, "saved": True,
            })
            page.evaluate("renderAllBlocks(); refreshMockReviewStatus();")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 3", timeout=10000)

            # ---- subject tabs: counts, active state, missing-positions note ----
            page.wait_for_function("document.querySelectorAll('.mock-subject-tab').length === 4", timeout=10000)
            tabs = page.evaluate("[...document.querySelectorAll('.mock-subject-tab')].map(b => b.textContent.trim())")
            check("four subject tabs rendered", len(tabs) == 4, tabs)
            check("Physics tab shows 2 / 45 added with 1 approved", "Physics 2 / 45 added" in tabs[1] and "1 approved" in tabs[1], tabs)
            check("Chemistry tab shows 1 / 45 added with 0 approved", "Chemistry 1 / 45 added" in tabs[2] and "0 approved" in tabs[2], tabs)
            check("Biology tab shows 0 / 90 added with 0 approved", "Biology 0 / 90 added" in tabs[3] and "0 approved" in tabs[3], tabs)
            check("All Questions tab is active by default", page.evaluate("document.querySelectorAll('.mock-subject-tab')[0].classList.contains('active')"))
            gaps_text = page.evaluate("document.getElementById('mockReviewGapsNote').textContent")
            check("Missing positions note shows", gaps_text.startswith("Missing positions:") and "2" in gaps_text, gaps_text)

            # ---- clicking a tab filters the list to that subject, in mock_position order ----
            page.evaluate("[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).click()")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 2", timeout=10000)
            check("Physics tab marked active after click",
                  page.evaluate("[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).classList.contains('active')"))
            check("All Questions tab no longer active",
                  not page.evaluate("document.querySelectorAll('.mock-subject-tab')[0].classList.contains('active')"))
            positions_shown = page.evaluate("[...document.querySelectorAll('.q-block input[id^=\\'position-\\']')].map(i => i.value)")
            check("Physics tab shows only Physics questions, in position order", positions_shown == ["1", "2"], positions_shown)

            # ---- Add above/below present on every card (saved, in this tab) ----
            has_both_buttons_js = (
                "(id) => { const el = document.getElementById('block-' + id); "
                "return !!el.querySelector('button[onclick*=\"openMockAddAboveForBlock\"]') && "
                "!!el.querySelector('button[onclick*=\"openMockAddBelowForBlock\"]'); }"
            )
            for block_id in ["s1", "s2"]:
                has_both = page.evaluate(has_both_buttons_js, block_id)
                check(f"card {block_id} has both Add above/below buttons", has_both)

            # Deferred-save flow: the picker only ever inserts an unsaved, client-only block (no
            # DB row, no toast) -- Save lives on the card itself (saveAddedMockBlock), and the
            # block's client-side id is never reassigned across that save, so one id covers both
            # phases (unlike admin-pyq-preview.html's server-id swap).
            def insert_block(trigger_js):
                page.evaluate(trigger_js)
                page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
                page.wait_for_function("document.getElementById('mqaPositionHint').textContent !== 'Checking positions...'", timeout=10000)
                candidate = page.evaluate("document.getElementById('mqaPosition').value")
                page.click("#mqaInsert")
                page.wait_for_selector("#mqaOverlay", state="hidden", timeout=5000)
                page.wait_for_selector(".q-just-added-flash", timeout=10000)
                block_id = page.evaluate("document.querySelector('.q-just-added-flash').id").removeprefix("block-")
                return block_id, candidate

            def fill_block(block_id, question, a, b, c, d, answer):
                page.fill(f"#q-text-{block_id}", question)
                page.fill(f"#opt-a-{block_id}", a)
                page.fill(f"#opt-b-{block_id}", b)
                page.fill(f"#opt-c-{block_id}", c)
                page.fill(f"#opt-d-{block_id}", d)
                page.fill(f"#ans-{block_id}", answer)

            # ---- first add: below position 2 (Physics), with a real uploaded image ----
            a_id, candidate_a = insert_block("document.getElementById('block-s2').querySelector('button[onclick*=\"openMockAddBelowForBlock\"]').click()")
            check("default candidate position for Add below #2 is 3", candidate_a == "3")
            check("A is marked Unsaved right after insert, no DB row yet",
                  page.evaluate(f"!!document.getElementById('block-{a_id}').querySelector('.mqa-unsaved-badge')"))
            fill_block(a_id, "Sequential add A -- full text check", "A opt A", "A opt B", "A opt C", "A opt D", "b")
            page.check(f"#hasdiagram-{a_id}")
            page.set_input_files(f"#diagram-file-{a_id}", {"name": "test.png", "mimeType": "image/png", "buffer": TINY_PNG})
            page.wait_for_function(f"!!document.querySelector('#diagram-preview-{a_id} img')", timeout=15000)
            page.click(f"#save-btn-{a_id}")
            page.wait_for_function(f"!document.getElementById('block-{a_id}').querySelector('.mqa-unsaved-badge')", timeout=25000)

            check("A shows the Saved badge", page.evaluate(f"document.getElementById('saved-badge-{a_id}').style.display") == "inline-flex")
            check("A's diagram checkbox is checked (image persisted)", page.evaluate(f"document.getElementById('hasdiagram-{a_id}').checked") is True)
            check("A shows an uploaded diagram preview image", page.evaluate(f"!!document.querySelector('#diagram-preview-{a_id} img')"))
            page.wait_for_function(
                "[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).textContent.includes('3 / 45 added')",
                timeout=10000,
            )
            check("tab counts updated live after add A, no reload", True)

            # ---- second, immediate add: below the just-added (and now saved) card ----
            b_id, candidate_b = insert_block(f"document.getElementById('block-{a_id}').querySelector('button[onclick*=\"openMockAddBelowForBlock\"]').click()")
            check("default candidate position for Add below A is 4", candidate_b == "4")
            fill_block(b_id, "Sequential add B -- full text check", "B opt A", "B opt B", "B opt C", "B opt D", "a")
            page.click(f"#save-btn-{b_id}")
            page.wait_for_function(f"!document.getElementById('block-{b_id}').querySelector('.mqa-unsaved-badge')", timeout=25000)

            a_after = page.evaluate(f"[...document.querySelectorAll('#block-{a_id} textarea')].map(t => t.value)")
            check("A's question/options are still present, unchanged, after B is added",
                  a_after and a_after[0] == "Sequential add A -- full text check" and a_after[1:5] == ["A opt A", "A opt B", "A opt C", "A opt D"], a_after)
            check("A's answer is still correct after B is added", page.evaluate(f"document.getElementById('ans-{a_id}').value") == "b")
            check("A's image is still present after B is added", page.evaluate(f"!!document.querySelector('#diagram-preview-{a_id} img')"))
            b_after = page.evaluate(f"[...document.querySelectorAll('#block-{b_id} textarea')].map(t => t.value)")
            check("B's own question/options are present right after its own save",
                  b_after and b_after[0] == "Sequential add B -- full text check" and b_after[1:5] == ["B opt A", "B opt B", "B opt C", "B opt D"], b_after)
            check("no other card was blanked or removed (still 4 cards)", page.evaluate("document.querySelectorAll('.q-block').length") == 4)

            positions = page.evaluate("[...document.querySelectorAll('.q-block input[id^=\\'position-\\']')].map(i => i.value)")
            check("all 4 Physics cards appear in mock_position order", positions == ["1", "2", "3", "4"], positions)
            page.wait_for_function(
                "[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).textContent.includes('4 / 45 added')",
                timeout=10000,
            )
            approved_text = page.evaluate("[...document.querySelectorAll('.mock-subject-tab')].find(b => b.textContent.includes('Physics')).textContent")
            check("tab counts reflect both adds live, no reload", "4 / 45 added" in approved_text)
            check("approved count unchanged by plain adds (still 1 approved)", "1 approved" in approved_text, approved_text)

            # ---- a quick double click on the card's own Save button must not create a duplicate row ----
            c_id, _ = insert_block(f"document.getElementById('block-{b_id}').querySelector('button[onclick*=\"openMockAddBelowForBlock\"]').click()")
            fill_block(c_id, "Double click add -- should create exactly one row", "C opt A", "C opt B", "C opt C", "C opt D", "a")
            page.evaluate(f"document.getElementById('save-btn-{c_id}').click(); document.getElementById('save-btn-{c_id}').click();")
            page.wait_for_function(f"!document.getElementById('block-{c_id}').querySelector('.mqa-unsaved-badge')", timeout=25000)
            page.wait_for_function("document.querySelectorAll('.q-block').length === 5", timeout=15000)
            check("double click created exactly one new card, not two", page.evaluate("document.querySelectorAll('.q-block').length") == 5)
            check("no duplicate card ids in the DOM after the double click",
                  len(page.evaluate("[...document.querySelectorAll('.q-block')].map(e => e.id)")) ==
                  len(set(page.evaluate("[...document.querySelectorAll('.q-block')].map(e => e.id)"))))

            db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
            check("exactly 6 real rows in the database (3 seed + A + B + one double-click row)", len(db_rows) == 6, len(db_rows))

            check("no console errors through all actions", console_errors == [], console_errors)

            browser.close()
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME))
        _stop_server(server, uv_server, thread, run_on_server_loop)


# Regression test for the "Q#" header label on each scanned-block card showing the wrong number
# (e.g. two different cards both showing "Q1") because it used to be computed from the card's
# position in whichever array/list was being rendered, not from its own mock_position. Positions
# below are deliberately non-sequential with array/insertion order (16 then 17, matching the
# original bug report) to prove the label can't be coming from either one.
def test_qnumber_label_tracks_mock_position(server, sync_playwright):
    mock_name = "ZZ Test Qnum Labels"
    base, uv_server, thread, run_on_server_loop = _start_server(server, _admin_pdf_review_routes(server))
    try:
        run_on_server_loop(cleanup(server, mock_name))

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
                mock_name,
            )
            page.evaluate(_INJECT_BLOCK_JS, {
                "id": "p16", "question": "Pos 16", "option_a": "a", "option_b": "b", "option_c": "c", "option_d": "d",
                "correct_answer": "b", "subject": "Physics", "mock_position": 16, "saved": True,
            })
            page.evaluate(_INJECT_BLOCK_JS, {
                "id": "p17", "question": "Pos 17", "option_a": "a", "option_b": "b", "option_c": "c", "option_d": "d",
                "correct_answer": "b", "subject": "Physics", "mock_position": 17, "saved": True,
            })
            page.evaluate("renderAllBlocks(); refreshMockReviewStatus();")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 2", timeout=10000)

            def qlabel(block_id):
                return page.evaluate(f"document.getElementById('qnum-{block_id}').textContent")

            check("card at position 16 is labelled Q16, not Q1 (array index)", qlabel("p16") == "Q16", qlabel("p16"))
            check("card at position 17 is labelled Q17, not Q2 (array index)", qlabel("p17") == "Q17", qlabel("p17"))

            # ---- Add above on p16 (candidate 15) ----
            page.evaluate('document.getElementById("block-p16").querySelector(\'button[onclick*="openMockAddAboveForBlock"]\').click()')
            page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
            page.wait_for_function("document.getElementById('mqaPosition').value === '15'", timeout=5000)
            page.click("#mqaInsert")
            page.wait_for_selector("#mqaOverlay", state="hidden", timeout=5000)
            page.wait_for_selector(".q-just-added-flash", timeout=10000)
            above_id = page.evaluate("document.querySelector('.q-just-added-flash').id").removeprefix("block-")

            check("newly inserted card above is labelled Q15 (its own position), not Q1",
                  qlabel(above_id) == "Q15", qlabel(above_id))
            check("neighbour p16's label is still correct after Add above", qlabel("p16") == "Q16", qlabel("p16"))
            check("neighbour p17's label is still correct after Add above", qlabel("p17") == "Q17", qlabel("p17"))

            # Unsaved edit on a different card -- must survive every action below (no full re-render
            # of the card list is allowed to stomp it).
            page.fill("#q-text-p17", "Unsaved edit on p17 that must survive")

            # ---- Add below on p17 (candidate 18) ----
            page.evaluate('document.getElementById("block-p17").querySelector(\'button[onclick*="openMockAddBelowForBlock"]\').click()')
            page.wait_for_selector("#mqaOverlay", state="visible", timeout=5000)
            page.wait_for_function("document.getElementById('mqaPosition').value === '18'", timeout=5000)
            page.click("#mqaInsert")
            page.wait_for_selector("#mqaOverlay", state="hidden", timeout=5000)
            page.wait_for_function("document.querySelectorAll('.q-block').length === 4", timeout=10000)
            below_id = page.evaluate(
                f"[...document.querySelectorAll('.q-block')].map(e => e.id).find("
                f"i => i !== 'block-p16' && i !== 'block-p17' && i !== 'block-{above_id}')"
            ).removeprefix("block-")

            check("newly inserted card below is labelled Q18 (its own position)", qlabel(below_id) == "Q18", qlabel(below_id))
            check("earlier unsaved edit on p17 survived the second add (no full re-render stomped it)",
                  page.evaluate("document.getElementById('q-text-p17').value") == "Unsaved edit on p17 that must survive")

            # ---- editing a saved card's Position field live-updates just its own label ----
            page.fill("#position-p16", "20")
            check("editing p16's Position field live-updates its own label to Q20", qlabel("p16") == "Q20", qlabel("p16"))
            check("p17's label is unaffected by editing a different card's position", qlabel("p17") == "Q17", qlabel("p17"))
            check("p17's unsaved text edit is still untouched after editing p16's position",
                  page.evaluate("document.getElementById('q-text-p17').value") == "Unsaved edit on p17 that must survive")

            page.fill("#position-p16", "")
            check("a blank position shows 'Q-', not a wrong number", qlabel("p16") == "Q-", qlabel("p16"))
            page.fill("#position-p16", "999")
            check("an out-of-range position shows 'Q-', not a wrong number", qlabel("p16") == "Q-", qlabel("p16"))
            page.fill("#position-p16", "16")
            check("restoring a valid position restores the correct label", qlabel("p16") == "Q16", qlabel("p16"))

            # ---- remove relabels correctly (full list re-render from the fixed template) ----
            page.evaluate(f'document.getElementById("block-{above_id}").querySelector(\'button[onclick*="removeBlock"]\').click()')
            page.wait_for_selector(".confirm-modal-ok", state="visible", timeout=5000)
            page.click(".confirm-modal-ok")
            page.wait_for_function("document.querySelectorAll('.q-block').length === 3", timeout=10000)
            check("p16 still labelled Q16 after removing its neighbour", qlabel("p16") == "Q16", qlabel("p16"))
            check("p17 still labelled Q17 after removing a different card", qlabel("p17") == "Q17", qlabel("p17"))
            check("the remaining added-below card is still labelled Q18 after a remove elsewhere",
                  qlabel(below_id) == "Q18", qlabel(below_id))
            check("p17's unsaved text edit survived the remove", page.evaluate("document.getElementById('q-text-p17').value") == "Unsaved edit on p17 that must survive")

            check("no console errors through all actions", console_errors == [], console_errors)

            browser.close()
    finally:
        run_on_server_loop(cleanup(server, mock_name))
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

    print("# Mock review subject tabs + sequential adds (admin-pdf-review.html)")
    test_pdf_review_tabs_and_sequential_adds(server, sync_playwright)

    print("# Mock review Q-number label tracks mock_position, not array index (admin-pdf-review.html)")
    test_qnumber_label_tracks_mock_position(server, sync_playwright)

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
