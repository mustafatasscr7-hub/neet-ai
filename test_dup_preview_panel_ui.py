"""UI test for admin-pyq-preview.html's duplicate-badge side panel.

The yellow "N% the same as question ..." badge (reviewWarningsHtml, driven by the server's
duplicate_of warning -- see _attach_pyq_review_warnings in server.py) used to be a plain
<a href="?id=...&nbsp;target="_blank"> that navigated away from the review queue. It is now a
<button> that opens a right-hand slide-in panel (#dupPreviewOverlay / .dup-preview-panel) loading
that other question in place, editable, with Save/Reject (error)/Delete actions.

Drives the real admin-pyq-preview.html entirely offline, same harness as
test_admin_pyq_review_gate_ui.py/test_ncert_saveall_dirty_tracking_repro.py: a background static
file server, every non-127.0.0.1 request aborted, window.fetch mocked for every endpoint this
page calls.

Covers:
1. Clicking the badge opens the panel without navigating or opening a new tab/popup; the badge
   itself is a real <button> (keyboard-operable), not a link.
2. The panel is a proper dialog: role="dialog" + aria-modal="true"; focus moves into it on open
   and returns to the badge that opened it once it closes.
3. The panel loads the OTHER question via the same /admin/pyq-search?id=...&full=true&warnings=true
   endpoint already used elsewhere on this page, and shows it read-only (year/subject/chapter/
   status) plus editable (question/options/answer key, the last one only when the row has one).
4. Save PATCHes /admin/pyq-update/{id} with exactly the edited fields and shows a "Saved" message.
5. Reject (error) posts to /admin/pyq-reject with the duplicate row's own id (not the main card's),
   then closes the panel and re-fetches the list.
6. Delete calls DELETE /admin/pyq-delete/{id} through the same confirm dialog as every other
   Delete button, pushes an undo entry (Ctrl+Z after still restores it via /admin/pyq-bulk-create),
   then closes the panel and re-fetches the list.
7. Esc and a click on the dimmed backdrop both close the panel; a click inside the panel does not.
8. A row that fails to load (not found, or a network error) shows an inline error instead of a
   blank/broken panel.
9. Question/option text containing "<script>" and quotes is rendered as inert text -- no <script>
   element is created, no injected onXxx attribute fires, and the field's real value round-trips
   byte-for-byte once HTML-unescaped.

Run with: python test_dup_preview_panel_ui.py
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


def serve(directory, port):
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=directory, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


DUP_ID = "d59c591e-1111-2222-3333-444455556666"
MAIN_ID = "aaaaaaaa-0000-1111-2222-333344445555"
MISSING_ID = "99999999-9999-9999-9999-999999999999"
NETWORK_FAIL_ID = "00000000-0000-0000-0000-000000000000"
XSS_TEXT = '<script>window.__xssFired = true;</script>"quoted"'

# Mocks window.fetch for every endpoint this page/panel touches. State lives on window.__state so
# a save can mutate it; window.__calls records every call (path/method/body) for assertions.
MOCK_FETCH = """(cfg) => {
    window.__calls = [];
    window.__state = { correctAnswer: cfg.correctAnswer, question: cfg.dupQuestion };
    const mainRow = () => ({
        id: cfg.mainId, year: 2021, subject: 'Physics', chapter: 'Laws of Motion',
        question: 'Main question text', option_a: 'A1', option_b: 'B1', option_c: 'C1', option_d: 'D1',
        correct_answer: 'a', review_status: 'pending', is_active: true,
        warnings: [{ code: 'duplicate', duplicate_of: cfg.dupId, text: '100% the same as question ' + cfg.dupId.slice(0, 8) }]
    });
    const dupRow = () => ({
        id: cfg.dupId, year: 2020, subject: 'Physics', chapter: 'Gravitation',
        question: window.__state.question, option_a: cfg.dupOptA || 'Opt A',
        option_b: 'Opt B', option_c: 'Opt C', option_d: 'Opt D',
        correct_answer: window.__state.correctAnswer, review_status: 'approved', is_active: true
    });
    window.fetch = async (url, opts) => {
        const u = new URL(String(url), window.location.href);
        const path = u.pathname;
        const method = (opts && opts.method) || 'GET';
        window.__calls.push({ path, method, qs: u.search, body: opts && opts.body ? JSON.parse(opts.body) : null });
        const json = (body, status) => new Response(JSON.stringify(body), { status: status || 200, headers: { 'Content-Type': 'application/json' } });
        if (path === '/admin/pyq-search') {
            const id = u.searchParams.get('id');
            if (id === cfg.missingId) return json({ rows: [] });
            if (id === cfg.networkFailId) throw new TypeError('Failed to fetch');
            if (id === cfg.dupId) return json({ rows: [dupRow()] });
            if (id === cfg.mainId) return json({ rows: [mainRow()] });
            return json({ rows: [mainRow()], total: 1 });
        }
        if (path.startsWith('/admin/pyq-update/')) {
            const id = path.split('/').pop();
            const sent = opts && opts.body ? JSON.parse(opts.body) : {};
            if ('correct_answer' in sent) window.__state.correctAnswer = sent.correct_answer;
            if ('question' in sent) window.__state.question = sent.question;
            return json({ updated: Object.assign({ id }, sent) });
        }
        if (path === '/admin/pyq-reject') {
            const sent = opts && opts.body ? JSON.parse(opts.body) : {};
            return json({ updated: Object.assign({}, dupRow(), { review_status: 'rejected', reject_reason: sent.reason }) });
        }
        if (path.startsWith('/admin/pyq-delete/')) {
            const id = path.split('/').pop();
            return json({ deleted: Object.assign({}, dupRow(), { id }) });
        }
        if (path === '/admin/pyq-bulk-create') {
            return json({ inserted: 1 });
        }
        return json({});
    };
}"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIPPED: the `playwright` package is not installed (pip install playwright && playwright install chromium).")
        return True

    port = 8000 + (os.getpid() % 1000) + 51000
    httpd, thread = serve(HERE, port)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            base_url = f"http://127.0.0.1:{port}"

            def new_page(dup_question="Duplicate question text", correct_answer="b", dup_opt_a=None):
                ctx = browser.new_context()
                pg = ctx.new_page()
                # Hard rule: every request this page's own startup code (enterDashboard(), fired
                # the instant sessionStorage.admin_key is truthy) or anything else on the page
                # fires must stay local. env-config.js resolves API_BASE to the REAL production
                # Railway backend on a plain 127.0.0.1 host, so without this, a fake admin_key
                # would send real, authenticated-looking requests at prod.
                pg.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
                dialogs = []
                pg.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
                errs = []
                pg.on("pageerror", lambda exc: errs.append(str(exc)))
                pg.add_init_script("sessionStorage.setItem('admin_key', 'test-admin-key');")
                pg.goto(f"{base_url}/admin-pyq-preview.html", wait_until="domcontentloaded")
                pg.wait_for_function("typeof openDupPreviewPanel === 'function'", timeout=15000)
                # parseWithMath (called by questionCardHtml for question/option text) needs the
                # real page's marked/DOMPurify/katex CDN scripts, which the route block above
                # never lets through -- stubbed as plain pass-throughs, same as
                # test_admin_pyq_review_gate_ui.py does for this same page.
                pg.evaluate("""() => {
                    window.DOMPurify = { sanitize: (h) => h };
                    window.marked = { parse: (h) => h };
                    window.katex = { renderToString: (s) => s };
                }""")
                pg.evaluate(MOCK_FETCH, {
                    "dupId": DUP_ID, "mainId": MAIN_ID, "missingId": MISSING_ID, "networkFailId": NETWORK_FAIL_ID,
                    "correctAnswer": correct_answer, "dupQuestion": dup_question, "dupOptA": dup_opt_a,
                })
                return pg, errs, dialogs

            print("\n# Clicking the duplicate badge opens the side panel, not a new tab/navigation")
            popups = []
            page, errs, dialogs = new_page()
            page.context.on("page", lambda p2: popups.append(p2))
            page.evaluate("loadResults()")
            page.wait_for_selector(".q-warn", timeout=5000)
            badge_text = page.inner_text(".q-warn")
            check("badge text matches the server's duplicate warning format", "100% the same as question" in badge_text, badge_text)
            badge_tag = page.eval_on_selector(".q-warn", "el => el.tagName")
            check("badge is a <button>, not an <a> (no href to navigate, keyboard-operable)", badge_tag == "BUTTON", badge_tag)
            page.click(".q-warn")
            page.wait_for_timeout(300)
            check("no popup/new tab was opened", len(popups) == 0, popups)
            check("url did not change (no navigation)", "id=" not in page.url, page.url)
            panel_open = page.eval_on_selector("#dupPreviewOverlay", "el => el.classList.contains('open')")
            check("panel overlay has the 'open' class", panel_open, panel_open)
            page.wait_for_selector("#dupPreviewQuestion", timeout=5000)
            qval = page.input_value("#dupPreviewQuestion")
            check("panel shows the duplicate question's own text (fetched via pyq-search?id=)", qval == "Duplicate question text", qval)
            meta = page.inner_text(".dup-preview-meta")
            check("panel shows year/subject/chapter read-only", "2020" in meta and "Physics" in meta and "Gravitation" in meta, meta)
            opt_a = page.input_value("#dupPreviewOptA")
            check("option A is editable and pre-filled", opt_a == "Opt A", opt_a)
            has_answer_field = page.query_selector("#dupPreviewAnswer") is not None
            check("answer key field shown (this dup question has one)", has_answer_field, has_answer_field)
            search_calls = page.evaluate("window.__calls.filter(c => c.path === '/admin/pyq-search' && c.qs.includes(" + repr(DUP_ID) + "))")
            check("panel loaded the row via the same /admin/pyq-search endpoint", len(search_calls) >= 1, search_calls)

            print("\n# The panel is a real dialog, and focus moves into it / back out on close")
            role = page.get_attribute(".dup-preview-panel", "role")
            aria_modal = page.get_attribute(".dup-preview-panel", "aria-modal")
            check("panel has role=\"dialog\"", role == "dialog", role)
            check("panel has aria-modal=\"true\"", aria_modal == "true", aria_modal)
            focused_in_panel = page.evaluate("document.querySelector('.dup-preview-panel').contains(document.activeElement)")
            check("focus moved into the panel on open", focused_in_panel, focused_in_panel)
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            focused_is_badge = page.evaluate("document.activeElement.classList.contains('q-warn')")
            check("Esc closed the panel AND returned focus to the badge that opened it", focused_is_badge, focused_is_badge)

            print("\n# Save edits the duplicate question through the existing update endpoint")
            page.click(".q-warn")
            page.wait_for_selector("#dupPreviewQuestion", timeout=5000)
            page.fill("#dupPreviewQuestion", "Edited duplicate text")
            page.fill("#dupPreviewOptB", "Edited B")
            page.click(".dup-preview-actions >> text=Save")
            page.wait_for_selector("#dupPreviewSavedMsg", state="visible", timeout=5000)
            saved_text = page.inner_text("#dupPreviewSavedMsg")
            check("'Saved' confirmation shown inside the panel", saved_text.strip() == "Saved", saved_text)
            update_calls = page.evaluate("window.__calls.filter(c => c.path === '/admin/pyq-update/" + DUP_ID + "')")
            check("Save PATCHed /admin/pyq-update/<id>", len(update_calls) == 1, update_calls)
            if update_calls:
                body = update_calls[0]["body"]
                check("payload carries the edited question text", body.get("question") == "Edited duplicate text", body)
                check("payload carries the edited option B", body.get("option_b") == "Edited B", body)
            panel_still_open = page.eval_on_selector("#dupPreviewOverlay", "el => el.classList.contains('open')")
            check("panel stays open after Save (not closed)", panel_still_open, panel_still_open)
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)

            print("\n# Clicking the backdrop closes the panel; a click inside it does not")
            page.click(".q-warn")
            page.wait_for_selector("#dupPreviewQuestion", timeout=5000)
            page.click("#dupPreviewQuestion")
            page.wait_for_timeout(100)
            still_open_after_inside_click = page.eval_on_selector("#dupPreviewOverlay", "el => el.classList.contains('open')")
            check("clicking inside the panel does not close it", still_open_after_inside_click, still_open_after_inside_click)
            page.evaluate("document.getElementById('dupPreviewOverlay').click()")
            page.wait_for_timeout(300)
            panel_open_after_backdrop = page.eval_on_selector("#dupPreviewOverlay", "el => el.classList.contains('open')")
            check("backdrop click closed the panel", not panel_open_after_backdrop, panel_open_after_backdrop)

            print("\n# Only one panel at a time -- re-opening just replaces its content")
            overlay_count = page.eval_on_selector_all("#dupPreviewOverlay", "els => els.length")
            check("exactly one overlay element exists in the DOM", overlay_count == 1, overlay_count)

            print("\n# Reject (error) calls the same reject endpoint, closes the panel, refreshes the list")
            page.click(".q-warn")
            page.wait_for_selector("#dupPreviewQuestion", timeout=5000)
            page.click(".dup-preview-actions >> text=Reject (error)")
            page.wait_for_selector("#dupPreviewRejectArea select", timeout=5000)
            page.click("#dupPreviewRejectArea >> text=Confirm")
            page.wait_for_timeout(300)
            reject_calls = page.evaluate("window.__calls.filter(c => c.path === '/admin/pyq-reject')")
            check("called the existing /admin/pyq-reject endpoint", len(reject_calls) == 1, reject_calls)
            if reject_calls:
                check("rejected the duplicate question's id, not the main card's", reject_calls[0]["body"].get("id") == DUP_ID, reject_calls[0])
            panel_open_after_reject = page.eval_on_selector("#dupPreviewOverlay", "el => el.classList.contains('open')")
            check("panel closed after Reject", not panel_open_after_reject, panel_open_after_reject)
            list_refresh_calls = page.evaluate("window.__calls.filter(c => c.path === '/admin/pyq-search' && !c.qs.includes('id='))")
            check("the list was refreshed (a fresh /admin/pyq-search list call happened)", len(list_refresh_calls) >= 1, list_refresh_calls)

            print("\n# Delete calls the same delete endpoint, closes the panel, refreshes the list, and Ctrl+Z still undoes it")
            page.click(".q-warn")
            page.wait_for_selector("#dupPreviewQuestion", timeout=5000)
            page.click(".dup-preview-actions >> text=Delete")
            page.wait_for_selector(".confirm-modal-ok", timeout=5000)
            page.click(".confirm-modal-ok")
            page.wait_for_timeout(300)
            delete_calls = page.evaluate(f"window.__calls.filter(c => c.path === '/admin/pyq-delete/{DUP_ID}' && c.method === 'DELETE')")
            check("called the existing DELETE /admin/pyq-delete/<id> endpoint", len(delete_calls) == 1, delete_calls)
            panel_open_after_delete = page.eval_on_selector("#dupPreviewOverlay", "el => el.classList.contains('open')")
            check("panel closed after Delete", not panel_open_after_delete, panel_open_after_delete)
            page.evaluate("document.activeElement.blur()")  # Ctrl+Z's global handler skips INPUT/TEXTAREA focus
            page.keyboard.press("Control+z")
            page.wait_for_timeout(300)
            undo_calls = page.evaluate("window.__calls.filter(c => c.path === '/admin/pyq-bulk-create')")
            check("Ctrl+Z after Delete still calls the existing undo (bulk-create restore) endpoint", len(undo_calls) == 1, undo_calls)
            if undo_calls:
                restored_ids = [q.get("id") for q in (undo_calls[0]["body"] or {}).get("questions", [])]
                check("the restored row is the one just deleted from the panel", restored_ids == [DUP_ID], restored_ids)

            print("\n# A duplicate question with NO answer key hides the Answer key field")
            page2, errs2, _ = new_page(correct_answer=None)
            page2.evaluate("loadResults()")
            page2.wait_for_selector(".q-warn", timeout=5000)
            page2.click(".q-warn")
            page2.wait_for_selector("#dupPreviewQuestion", timeout=5000)
            has_answer_field2 = page2.query_selector("#dupPreviewAnswer") is not None
            check("no answer key field when the duplicate question has none", not has_answer_field2, has_answer_field2)
            page2.close()

            print("\n# A failed load (row not found) shows an inline error, not a blank/broken panel")
            page3, errs3, _ = new_page()
            page3.evaluate(f"openDupPreviewPanel('{MISSING_ID}')")
            page3.wait_for_selector("#dupPreviewBody .empty-text", timeout=5000)
            missing_msg = page3.inner_text("#dupPreviewBody")
            check("a missing row shows a 'could not find' message", "Could not find" in missing_msg, missing_msg)
            check("no page error was thrown handling the missing row", not errs3, errs3)

            print("\n# A failed load (network error) shows an inline error too")
            page3.evaluate(f"openDupPreviewPanel('{NETWORK_FAIL_ID}')")
            page3.wait_for_selector("#dupPreviewBody .empty-text", timeout=5000)
            network_err_msg = page3.inner_text("#dupPreviewBody")
            check("a network failure shows a 'could not reach server' message", "Could not reach server" in network_err_msg, network_err_msg)
            page3.close()

            print("\n# <script> and quotes in question/option text are rendered as inert text, never executed")
            page4, errs4, dialogs4 = new_page(dup_question=XSS_TEXT, dup_opt_a=XSS_TEXT)
            page4.evaluate("loadResults()")
            page4.wait_for_selector(".q-warn", timeout=5000)
            page4.click(".q-warn")
            page4.wait_for_selector("#dupPreviewQuestion", timeout=5000)
            no_script_tag = page4.eval_on_selector_all("#dupPreviewBody script", "els => els.length") == 0
            check("no <script> element was created in the panel from the question text", no_script_tag, no_script_tag)
            xss_fired = page4.evaluate("window.__xssFired === true")
            check("the injected <script> never executed", not xss_fired, xss_fired)
            check("no alert/confirm/prompt dialog fired from the injected text", not dialogs4, dialogs4)
            qval_roundtrip = page4.input_value("#dupPreviewQuestion")
            check("question field's real value round-trips the raw text byte-for-byte", qval_roundtrip == XSS_TEXT, qval_roundtrip)
            opt_a_roundtrip = page4.input_value("#dupPreviewOptA")
            check("option A's real value round-trips the raw text byte-for-byte (quotes didn't break the attribute)", opt_a_roundtrip == XSS_TEXT, opt_a_roundtrip)
            opt_a_has_no_injected_handler = page4.eval_on_selector("#dupPreviewOptA", "el => el.onmouseover == null && !el.hasAttribute('onmouseover')")
            check("no attribute was injected onto the option A input by the quote in its text", opt_a_has_no_injected_handler, opt_a_has_no_injected_handler)
            check("no page error was thrown rendering the XSS-attempt text", not errs4, errs4)
            page4.close()

            browser.close()
    finally:
        httpd.shutdown()

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
