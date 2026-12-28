"""Regression test for a reported mock-review Save bug: a reviewer presses the per-question Save
button on a scanned mock question (often a flagged / Gemini-Vision-re-read card with Answer, Year,
Source tag, Class and Chapter left blank for later) and the question does not get saved.

Root cause found: checkDuplicates()'s fuzzy-similarity check only skips comparing against a row
when a Chapter IS set and differs (`if (scopeChapter && row.chapter !== scopeChapter) return;`).
When Chapter is left blank -- exactly the state of a freshly scanned or Vision-flagged card the
reviewer hasn't classified yet -- that guard does nothing, so the similarity check runs against
EVERY existing row in the whole subject, not just the (nonexistent) matching chapter. A >=60%
word-overlap false positive against a totally unrelated existing question (common with ordinary
shared academic wording) silently turns the FIRST Save click into a "Save anyway?" confirmation
state instead of actually saving -- no database write, no visible error, just a subtle button-text
change and a small warning line easy to miss while reviewing many cards. A second click does save.
Fix: the fuzzy-similarity check (not the unambiguous exact-text check, which still runs regardless
of chapter) is now skipped entirely when no chapter is set yet, since there is no sensible chapter
scope to compare against -- `if (!scopeChapter || row.chapter !== scopeChapter) return;`.

This drives the real admin-pdf-review.html and contractor-pdf-review.html pages with Playwright
against the real backend and real Supabase (same local-uvicorn, CORS-free technique as
test_mock_review_edit_no_revert.py). Blocks are injected directly into the page's own `blocks`
array (the shape a real scan + Gemini-Vision-rereader produces) instead of running a real scan, so
this makes no model call. Every test row is deleted during cleanup, verified zero left afterward.
SKIPPED (exit 0) if playwright or real credentials are missing. Logs no question text or secrets.

Run with: .venv/Scripts/python.exe test_mock_review_save_blank_fields.py
"""
import asyncio
import os
import sys
import threading
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

MOCK_NAME = "ZZ Test Save"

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


async def fetch_rows(server, mock_name, select="*"):
    resp = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{mock_name}", "select": select},
    )
    resp.raise_for_status()
    return resp.json()


async def delete_rows(server, mock_name):
    rows = await fetch_rows(server, mock_name, select="id")
    ids = [str(r["id"]) for r in rows]
    if ids:
        resp = await server.async_client.delete(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
            params={"id": f"in.({','.join(ids)})"},
        )
        print(f"cleanup: deleted {len(ids)} test row(s) for {mock_name!r}, status {resp.status_code}")


async def cleanup(server, mock_name):
    await delete_rows(server, mock_name)
    leftover = await fetch_rows(server, mock_name, select="id")
    check(f"no test rows left behind under {mock_name!r} after cleanup", leftover == [], leftover)


def _start_server(server):
    # One shared server for the whole run -- see test_mock_review_edit_no_revert.py for why a
    # second uvicorn instance in this process is unsafe (server.py's own OpenAI warmup call binds
    # to whichever event loop is running at startup).
    import uvicorn
    from fastapi.responses import HTMLResponse, Response

    port = 8000 + (os.getpid() % 1000) + 30200
    base = f"http://127.0.0.1:{port}"

    for page_filename in ("admin-pdf-review.html", "contractor-pdf-review.html"):
        def _make_page(page_filename=page_filename):
            def _serve():
                with open(os.path.join(HERE, page_filename), "r", encoding="utf-8") as f:
                    text = f.read()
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


_INJECT_BLOCK_JS = """
(b) => {
  blocks.push(Object.assign({
    option_a_diagram_url: null, option_b_diagram_url: null, option_c_diagram_url: null, option_d_diagram_url: null,
    source_page: null, display_number: null,
    review_reason: null, crop_image_b64: null,
    question_type: 'mcq', has_diagram: false, diagram_url: null, savePending: false
  }, b));
}
"""

# Question text containing: backslashes, braces, \text{\AA}, the real Angstrom character, a
# percent sign, a double quote, a single quote (apostrophe), and an embedded newline.
LATEX_QUESTION = (
    'A sample has lattice spacing $d = 2.5\\,\\text{\\AA}$ (i.e. $2.5$ Å), and the '
    'diffraction angle satisfies "Bragg\'s law" at 50% intensity.\nWhich relation holds?'
)

FLAGGED_VISION_BLOCK = dict(
    id="fv1", question=LATEX_QUESTION,
    option_a='$2d\\sin\\theta = n\\lambda$', option_b='$d\\sin\\theta = n\\lambda/2$',
    option_c='$2d\\cos\\theta = n\\lambda$', option_d='$d = n\\lambda$',
    correct_answer="", subject="Physics", mock_position=23,
    chapter=None, year=None, class_=None, source_tag=None,
    needs_review=True, model_read=True, saved=False,
)

CHEMISTRY_BLOCK = dict(
    id="c1", question="A plain Chemistry mock question, all fields filled in.",
    option_a="opt a", option_b="opt b", option_c="opt c", option_d="opt d",
    correct_answer="c", subject="Chemistry", mock_position=61,
    chapter=None, year=2022, class_=11, source_tag="NEET 2022",
    needs_review=False, model_read=False, saved=False,
)

DIAGRAM_BLOCK = dict(
    id="dg1", question="A Biology question with a diagram checkbox on, fields blank.",
    option_a="a", option_b="b", option_c="c", option_d="d",
    correct_answer="", subject="Biology", mock_position=101,
    chapter=None, year=None, class_=None, source_tag=None,
    needs_review=False, model_read=False, saved=False, has_diagram=True,
)

ALL_BLOCKS = (FLAGGED_VISION_BLOCK, CHEMISTRY_BLOCK, DIAGRAM_BLOCK)


def _open_mock_review(page, server, base, page_filename, mock_name):
    page.add_init_script(f"sessionStorage.setItem('admin_key', {server.ADMIN_PASSWORD!r});")
    page.goto(f"{base}/{page_filename}")
    page.wait_for_selector("#dashboard", state="visible", timeout=15000)
    page.evaluate(
        "(m) => { mockMode = true; currentMockName = m; "
        "blocks = []; document.getElementById('summaryBar').style.display = 'flex'; "
        "const el = document.getElementById('mockNameInput'); if (el) el.value = m; }",
        mock_name,
    )


def test_per_question_save_blank_fields_and_latex(page_filename, server, sync_playwright, base, run_on_server_loop):
    """Each block (flagged+Vision+LaTeX+blank fields, a fully-filled Chemistry block, and a
    diagram-checked Biology block) saved one at a time via its own Save button."""
    try:
        run_on_server_loop(cleanup(server, MOCK_NAME))
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            console_errors = []
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: console_errors.append(str(exc)))

            _open_mock_review(page, server, base, page_filename, MOCK_NAME)
            for b in ALL_BLOCKS:
                page.evaluate(_INJECT_BLOCK_JS, b)
            page.evaluate("renderAllBlocks();")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 3", timeout=10000)

            for b in ALL_BLOCKS:
                bid = b["id"]
                page.click(f"#save-btn-{bid}")
                page.wait_for_function(f"document.getElementById('save-btn-{bid}').textContent === 'Saved'", timeout=15000)
                badge = page.evaluate(f"document.getElementById('saved-badge-{bid}').textContent")
                check(f"[{page_filename}] block {bid}: saved badge shows 'Saved at HH:MM' on first click",
                      badge.startswith("Saved at ") and ":" in badge, badge)

            console_errors_relevant = [e for e in console_errors if "favicon" not in e and "apple-touch-icon" not in e]
            check(f"[{page_filename}] no unexpected console errors", console_errors_relevant == [], console_errors_relevant)
            browser.close()

        db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
        check(f"[{page_filename}] exactly 3 rows saved", len(db_rows) == 3, len(db_rows))
        by_position = {r["mock_position"]: r for r in db_rows}

        fv = by_position.get(23)
        check(f"[{page_filename}] flagged/Vision row exists at its position", fv is not None, by_position.keys())
        if fv:
            check(f"[{page_filename}] LaTeX question text preserved byte-for-byte", fv["question"] == LATEX_QUESTION, fv["question"])
            check(f"[{page_filename}] LaTeX option A preserved byte-for-byte", fv["option_a"] == FLAGGED_VISION_BLOCK["option_a"], fv["option_a"])
            check(f"[{page_filename}] blank Answer stored as empty string, not a placeholder", fv["correct_answer"] == "", fv["correct_answer"])
            check(f"[{page_filename}] blank Year stored as null", fv["year"] is None, fv["year"])
            check(f"[{page_filename}] blank Class stored as null", fv["class"] is None, fv["class"])
            check(f"[{page_filename}] blank Source tag stored as null", fv["source_tag"] is None, fv["source_tag"])
            check(f"[{page_filename}] blank Chapter stored as null", fv["chapter"] is None, fv["chapter"])
            check(f"[{page_filename}] subject correct", fv["subject"] == "Physics", fv["subject"])

        chem = by_position.get(61)
        check(f"[{page_filename}] fully-filled Chemistry row holds its own Year/Source", chem is not None and
              chem["year"] == 2022 and chem["source_tag"] == "NEET 2022", chem)
        check(f"[{page_filename}] fully-filled Chemistry row holds its own Class (the class/class_ alias bug)",
              chem is not None and chem["class"] == 11, chem)

        diag = by_position.get(101)
        check(f"[{page_filename}] diagram-checked row has has_diagram=true, answer blank stored as ''", diag is not None and
              diag["has_diagram"] is True and diag["correct_answer"] == "", diag)
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME))


def test_save_all_reviewed_blank_fields_and_latex(page_filename, server, sync_playwright, base, run_on_server_loop):
    """The same three blocks saved together via the bottom 'Save All Reviewed' button."""
    try:
        run_on_server_loop(cleanup(server, MOCK_NAME))
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            console_errors = []
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: console_errors.append(str(exc)))
            page.on("dialog", lambda d: d.accept())

            _open_mock_review(page, server, base, page_filename, MOCK_NAME)
            for b in ALL_BLOCKS:
                page.evaluate(_INJECT_BLOCK_JS, b)
            page.evaluate("renderAllBlocks();")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 3", timeout=10000)

            page.evaluate("saveAllReviewed()")
            page.wait_for_function("document.getElementById('save-btn-fv1').textContent === 'Saved'", timeout=15000)
            for b in ALL_BLOCKS:
                bid = b["id"]
                check(f"[{page_filename}] Save All Reviewed: block {bid} marked Saved",
                      page.evaluate(f"document.getElementById('save-btn-{bid}').textContent") == "Saved")

            console_errors_relevant = [e for e in console_errors if "favicon" not in e and "apple-touch-icon" not in e]
            check(f"[{page_filename}] Save All Reviewed: no unexpected console errors", console_errors_relevant == [], console_errors_relevant)
            browser.close()

        db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
        check(f"[{page_filename}] Save All Reviewed: exactly 3 rows saved", len(db_rows) == 3, len(db_rows))
        by_position = {r["mock_position"]: r for r in db_rows}
        fv = by_position.get(23)
        check(f"[{page_filename}] Save All Reviewed: LaTeX question preserved byte-for-byte", fv is not None and fv["question"] == LATEX_QUESTION,
              fv["question"] if fv else None)
        check(f"[{page_filename}] Save All Reviewed: blank Chapter/Year/Class/Source stored as null", fv is not None and
              fv["chapter"] is None and fv["year"] is None and fv["class"] is None and fv["source_tag"] is None, fv)
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME))


async def seed_unrelated_chapter_row(server, mock_name):
    """An existing APPROVED row in a different chapter of the same subject, worded closely enough
    to the flagged block's question to cross the 60%-word-overlap similarity bar if compared
    chapter-unscoped -- the exact condition the bug fix addresses."""
    row = dict(
        subject="Physics", chapter="Units and Measurements",
        question="A beam of monochromatic light with wavelength incident on a crystal plane shows "
                 "diffraction according to the standard relation for lattice spacing and diffraction "
                 "angle in the experiment.",
        option_a="n lambda", option_b="2 d sin theta", option_c="d cos theta", option_d="2 n lambda",
        correct_answer="b", source="mock", mock_name=mock_name, mock_position=150,
        has_diagram=False, is_active=True, uploaded_by="admin", review_status="approved",
    )
    resp = await server.async_client.post(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers={**server.ADMIN_HEADERS, "Prefer": "return=representation"},
        json=row,
    )
    resp.raise_for_status()
    return resp.json()[0]


NEW_BLANK_CHAPTER_BLOCK = dict(
    id="bc1",
    question="A beam of monochromatic light with wavelength incident on a crystal plane shows "
              "diffraction according to the standard relation for lattice spacing and diffraction "
              "angle, re-read from the source image because the deterministic scan flagged this "
              "question on page 3.",
    option_a='$2d\\sin\\theta = n\\lambda$', option_b='$d\\sin\\theta = n\\lambda/2$',
    option_c='$2d\\cos\\theta = n\\lambda$', option_d='$d = n\\lambda$',
    correct_answer="", subject="Physics", mock_position=23,
    chapter=None, year=None, class_=None, source_tag=None,
    needs_review=True, model_read=True, saved=False,
)


def test_blank_chapter_saves_on_first_click_not_false_flagged_as_duplicate(page_filename, server, sync_playwright, base, run_on_server_loop):
    """THE reported bug's regression test: a Vision-flagged question with Chapter left blank must
    save on the first Save click even when the subject already has an unrelated-chapter question
    with overlapping wording -- it must not be silently treated as a 'Save anyway?' duplicate."""
    try:
        run_on_server_loop(cleanup(server, MOCK_NAME))
        run_on_server_loop(seed_unrelated_chapter_row(server, MOCK_NAME))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            _open_mock_review(page, server, base, page_filename, MOCK_NAME)
            page.evaluate(
                "({subj, q, ch}) => { mockExistingRowsBySubject[subj] = mockExistingRowsBySubject[subj] || []; "
                "mockExistingRowsBySubject[subj].push({question: q, chapter: ch, class: null}); }",
                {
                    "subj": "Physics",
                    "q": "A beam of monochromatic light with wavelength incident on a crystal plane shows "
                         "diffraction according to the standard relation for lattice spacing and diffraction "
                         "angle in the experiment.",
                    "ch": "Units and Measurements",
                },
            )
            page.evaluate(_INJECT_BLOCK_JS, NEW_BLANK_CHAPTER_BLOCK)
            page.evaluate("renderAllBlocks();")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 1", timeout=10000)

            chapter_now = page.evaluate("document.getElementById('chapter-bc1').value")
            check(f"[{page_filename}] new card's Chapter is blank, matching the reported scenario", chapter_now == "", chapter_now)

            page.click("#save-btn-bc1")
            page.wait_for_timeout(1500)
            btn_text = page.evaluate("document.getElementById('save-btn-bc1').textContent")
            warn_text = page.evaluate("document.getElementById('dup-warning-bc1').textContent")
            check(f"[{page_filename}] FIRST Save click saves immediately (no false duplicate block)",
                  btn_text == "Saved", (btn_text, warn_text))

            browser.close()

        db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
        new_row = next((r for r in db_rows if r["mock_position"] == 23), None)
        check(f"[{page_filename}] the blank-chapter question is actually in the database after one click",
              new_row is not None, [r["mock_position"] for r in db_rows])
    finally:
        run_on_server_loop(cleanup(server, MOCK_NAME))


def test_same_chapter_exact_duplicate_still_requires_confirmation(page_filename, server, sync_playwright, base, run_on_server_loop):
    """Regression safety: a genuine exact-text duplicate (same question, any chapter) must still
    require a second 'Save anyway?' click -- the fix only removes the chapter-unscoped FALSE
    positive, not real duplicate protection."""
    try:
        run_on_server_loop(cleanup(server, MOCK_NAME))
        exact_text = "This exact question text already exists once in the bank for this subject."
        run_on_server_loop(server.async_client.post(
            f"{server.SUPABASE_URL}/rest/v1/pyq", headers={**server.ADMIN_HEADERS, "Prefer": "return=representation"},
            json=dict(subject="Chemistry", chapter="Some Other Chapter", question=exact_text,
                      option_a="a", option_b="b", option_c="c", option_d="d", correct_answer="a",
                      source="mock", mock_name=MOCK_NAME, mock_position=70, has_diagram=False,
                      is_active=True, uploaded_by="admin", review_status="approved"),
        ))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(color_scheme="dark")
            page = context.new_page()
            _open_mock_review(page, server, base, page_filename, MOCK_NAME)
            page.evaluate(
                "({subj, q, ch}) => { mockExistingRowsBySubject[subj] = mockExistingRowsBySubject[subj] || []; "
                "mockExistingRowsBySubject[subj].push({question: q, chapter: ch, class: null}); }",
                {"subj": "Chemistry", "q": exact_text, "ch": "Some Other Chapter"},
            )
            dup_block = dict(
                id="dup1", question=exact_text, option_a="w", option_b="x", option_c="y", option_d="z",
                correct_answer="", subject="Chemistry", mock_position=71,
                chapter=None, year=None, class_=None, source_tag=None, needs_review=False, model_read=False, saved=False,
            )
            page.evaluate(_INJECT_BLOCK_JS, dup_block)
            page.evaluate("renderAllBlocks();")
            page.wait_for_function("document.querySelectorAll('#blocksContainer .q-block').length === 1", timeout=10000)

            page.click("#save-btn-dup1")
            page.wait_for_timeout(1000)
            btn_text_1 = page.evaluate("document.getElementById('save-btn-dup1').textContent")
            check(f"[{page_filename}] exact duplicate still blocks the first click (needs confirmation)",
                  btn_text_1 == "Save anyway?", btn_text_1)

            page.click("#save-btn-dup1")
            page.wait_for_function("document.getElementById('save-btn-dup1').textContent === 'Saved'", timeout=15000)

            browser.close()

        db_rows = run_on_server_loop(fetch_rows(server, MOCK_NAME))
        check(f"[{page_filename}] both the original and the confirmed duplicate exist after confirming", len(db_rows) == 2, len(db_rows))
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

    # contractor-pdf-review.html's login is guarded by verify_contractor_pdf_review, which checks
    # ONLY CONTRACTOR_PDF_KEY -- a local dev .env commonly has none set. This test is about the
    # client-side save/duplicate-check logic, not auth, so it borrows ADMIN_PASSWORD as a stand-in
    # contractor key for this process's lifetime only -- never written to .env.
    if not server.CONTRACTOR_PDF_KEY:
        server.CONTRACTOR_PDF_KEY = server.ADMIN_PASSWORD

    base, uv_server, thread, run_on_server_loop = _start_server(server)
    try:
        for page_filename in ("admin-pdf-review.html", "contractor-pdf-review.html"):
            print(f"-- {page_filename} --")
            test_per_question_save_blank_fields_and_latex(page_filename, server, sync_playwright, base, run_on_server_loop)
            test_save_all_reviewed_blank_fields_and_latex(page_filename, server, sync_playwright, base, run_on_server_loop)
            test_blank_chapter_saves_on_first_click_not_false_flagged_as_duplicate(page_filename, server, sync_playwright, base, run_on_server_loop)
            test_same_chapter_exact_duplicate_still_requires_confirmation(page_filename, server, sync_playwright, base, run_on_server_loop)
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
