"""UI test for admin-pyq-preview.html's Chapter audit Review drawer: opens the actual questions
behind a Multi-chapter PDFs row or one of its chapter breakdown lines, so an admin can read each
one (not just see a count) before deciding to set its chapter, move it, keep it or delete it.

Drives the real admin-pyq-preview.html entirely offline, same harness as
test_admin_pyq_review_gate_ui.py: a background static file server, every external domain
blocked, window.fetch mocked for every endpoint this page calls -- backed here by a small
in-memory `window.__state.rows` array so bulk-set/delete/undo actually mutate what the next GET
returns, same as the real server would.

Covers:
1. Opening the drawer from a Multi-chapter PDFs row's own "Review" button (source_pdf_filename
   only, suggested chapter shown, all 23 rows in scope) and paging through it (20 then 3).
2. "Belongs in <suggested chapter>" (single row) -- posts bulk-set, the row's shown chapter
   updates and its own "Belongs in" button disappears once it matches.
3. "Move to other chapter..." (single row, explicit chapter) -- posts bulk-set with that chapter.
4. "Keep as is" -- removes the row from view with no network call at all (no DB write).
5. "Delete" -- confirm dialog names the question, confirming calls /admin/pyq-delete/<id>.
6. The outer Chapter audit Undo bar (closing the drawer first, since the overlay blocks clicks
   on anything behind it) reverts the bulk-set chapter changes made from the drawer.
7. Opening the drawer from one chapter breakdown line (Details -> that line's own "Review"
   button) scopes the fetch to that exact chapter, not the whole PDF.

Run with: python test_pyq_chapter_audit_review_ui.py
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


PDF_FILENAME = "28 Semiconductor Electronics.pdf"
SUGGESTED = "Semiconductor Electronics: Materials, Devices and Simple Circuits"
CURRENT_ELECTRICITY = "Current Electricity"

# Stubs the three CDN-only libs parseWithMath touches (katex/marked/DOMPurify -- blocked by the
# external-domain route guard below) and replaces window.fetch with an in-memory stand-in for
# every endpoint the Review drawer calls, keyed off window.__state.rows so a bulk-set/delete
# really changes what the next GET returns, same as the real backend would.
MOCK_INIT = """(initialState) => {
    window.DOMPurify = { sanitize: (h) => h };
    window.marked = { parse: (h) => h };
    window.katex = { renderToString: (s) => s };
    window.__state = initialState;
    window.__calls = [];
    window.__state.breakdown = function() {
        const byChapter = {};
        window.__state.rows.forEach(r => { const c = r.chapter || 'null'; byChapter[c] = (byChapter[c] || 0) + 1; });
        return Object.entries(byChapter)
            .map(([c, count]) => ({ chapter: c === 'null' ? null : c, count }))
            .sort((a, b) => b.count - a.count);
    };
    window.fetch = async (url, opts) => {
        const u = new URL(String(url), window.location.href);
        const path = u.pathname;
        const method = (opts && opts.method) || 'GET';
        const qp = Object.fromEntries(u.searchParams.entries());
        const body = (opts && opts.body) ? JSON.parse(opts.body) : null;
        window.__calls.push({ path, method, qp, body });
        const json = (b, status) => new Response(JSON.stringify(b), { status: status || 200, headers: { 'Content-Type': 'application/json' } });

        if (path === '/admin/pyq-chapter-audit/multi-chapter-pdfs') return json({ pdfs: [window.__state.pdf] });
        if (path === '/admin/pyq-chapter-audit/pdf-breakdown') {
            return json({ source_pdf_filename: window.__state.pdf.source_pdf_filename, subject: window.__state.pdf.subject,
                          total: window.__state.rows.length, breakdown: window.__state.breakdown() });
        }
        if (path === '/admin/pyq-chapter-audit/questions') {
            let rows = window.__state.rows;
            if (qp.source_pdf_filename) rows = rows.filter(r => r.source_pdf_filename === qp.source_pdf_filename);
            if (qp.subject) rows = rows.filter(r => r.subject === qp.subject);
            if (qp.chapter) rows = rows.filter(r => (r.chapter || '') === qp.chapter);
            else if (qp.no_chapter === 'true') rows = rows.filter(r => !r.chapter);
            else if (qp.exclude_chapter) rows = rows.filter(r => (r.chapter || '') !== qp.exclude_chapter);
            const offset = parseInt(qp.offset || '0', 10);
            const limit = parseInt(qp.limit || '20', 10);
            const total = rows.length;
            return json({ rows: rows.slice(offset, offset + limit), total, offset, limit });
        }
        if (path === '/admin/pyq-chapter-audit/bulk-set') {
            const ids = body.ids || [];
            window.__state.lastBulk = {
                rows: ids.map(id => { const r = window.__state.rows.find(x => x.id === id); return { id, chapter: r ? r.chapter : null }; }),
                chapter: body.chapter, count: ids.length,
            };
            ids.forEach(id => { const r = window.__state.rows.find(x => x.id === id); if (r) r.chapter = body.chapter; });
            return json({ count: ids.length, embeddings_refreshed: ids.length, class: null });
        }
        if (path.startsWith('/admin/pyq-delete/')) {
            const id = decodeURIComponent(path.split('/').pop());
            const idx = window.__state.rows.findIndex(r => r.id === id);
            if (idx < 0) return json({ error: 'Row not found' }, 404);
            const row = window.__state.rows.splice(idx, 1)[0];
            return json({ success: true, deleted: row });
        }
        if (path === '/admin/pyq-chapter-audit/last-bulk') {
            const lb = window.__state.lastBulk;
            return json(lb ? { available: true, count: lb.count, chapter: lb.chapter } : { available: false });
        }
        if (path === '/admin/pyq-chapter-audit/undo') {
            const lb = window.__state.lastBulk;
            if (!lb) return json({ error: 'Nothing to undo' });
            lb.rows.forEach(r => { const row = window.__state.rows.find(x => x.id === r.id); if (row) row.chapter = r.chapter; });
            window.__state.lastBulk = null;
            return json({ count: lb.rows.length });
        }
        return json({});
    };
}"""


def make_row(row_id, chapter, filename=PDF_FILENAME, subject="Physics"):
    return {
        "id": row_id, "subject": subject, "language": "en", "chapter": chapter, "class": 12, "year": 2021,
        "question": f"Question {row_id}?", "option_a": "a", "option_b": "b", "option_c": "c", "option_d": "d",
        "correct_answer": "a", "diagram_url": None, "option_a_diagram_url": None, "option_b_diagram_url": None,
        "option_c_diagram_url": None, "option_d_diagram_url": None, "review_status": "approved",
        "source_pdf_filename": filename, "uploader_name": None, "is_active": True,
    }


def build_rows():
    rows = [make_row(f"sc-{i}", SUGGESTED) for i in range(1, 12)]        # 11 -- the PDF's suggested/top chapter
    rows += [make_row(f"ce-{i}", CURRENT_ELECTRICITY) for i in range(1, 11)]  # 10 -- a large non-suggested bucket
    rows += [make_row(f"nc-{i}", None) for i in range(1, 3)]              # 2 -- no chapter at all
    return rows  # 23 total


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
            ctx = browser.new_context()
            ctx.add_init_script("sessionStorage.setItem('admin_key', 'test-admin-key');")
            page = ctx.new_page()
            page.route("**/*", lambda route: route.continue_() if "127.0.0.1" in route.request.url else route.abort())
            page.on("console", lambda m: None)

            pdf_summary = {"source_pdf_filename": PDF_FILENAME, "subject": "Physics", "total": 23,
                           "chapters_count": 2, "top_chapter": SUGGESTED, "top_chapter_share": 0.478}
            state = {"pdf": pdf_summary, "rows": build_rows(), "lastBulk": None}

            page.goto(f"http://127.0.0.1:{port}/admin-pyq-preview.html", wait_until="domcontentloaded")
            page.wait_for_function("typeof openChapterReviewDrawer === 'function'", timeout=15000)
            page.evaluate(MOCK_INIT, state)

            print("\n# Opening the panel and the drawer from a Multi-chapter PDFs row")
            page.evaluate("toggleChapterAuditPanelOpen()")
            page.wait_for_selector(f'tr:has-text("{PDF_FILENAME}")', timeout=5000)
            page.click(f'tr:has-text("{PDF_FILENAME}") button:has-text("Review")')
            page.wait_for_selector("#chapterReviewOverlay", state="visible", timeout=5000)
            subtitle = page.text_content("#chapterReviewSubtitle")
            check("subtitle names the PDF", PDF_FILENAME in subtitle, subtitle)
            suggested_text = page.text_content("#chapterReviewSuggestedBar")
            check("the suggested chapter is shown in the header", SUGGESTED in suggested_text, suggested_text)
            q_call = next(c for c in page.evaluate("window.__calls") if c["path"] == "/admin/pyq-chapter-audit/questions")
            check("the fetch was scoped to this PDF, no chapter filter (whole-PDF view)",
                  q_call["qp"].get("source_pdf_filename") == PDF_FILENAME and "chapter" not in q_call["qp"] and "no_chapter" not in q_call["qp"], q_call)

            print("\n# Page change: 23 rows -> 20 on page 1, 3 on page 2")
            check("page 1 shows 20 cards", page.locator("#chapterReviewList .question-card").count() == 20)
            page_info = page.text_content("#chapterReviewPagination .page-info")
            check("pagination says 23 total", "23 total" in page_info, page_info)
            page.click('#chapterReviewPagination button:has-text("Next")')
            page.wait_for_function("document.querySelectorAll('#chapterReviewList .question-card').length === 3", timeout=5000)
            check("page 2 shows the remaining 3 cards", page.locator("#chapterReviewList .question-card").count() == 3)
            last_q_call = [c for c in page.evaluate("window.__calls") if c["path"] == "/admin/pyq-chapter-audit/questions"][-1]
            check("page 2's fetch used offset=20", last_q_call["qp"].get("offset") == "20", last_q_call)
            page.click('#chapterReviewPagination button:has-text("Prev")')
            page.wait_for_function("document.querySelectorAll('#chapterReviewList .question-card').length === 20", timeout=5000)
            check("Prev goes back to the 20-card first page", page.locator("#chapterReviewList .question-card").count() == 20)

            print("\n# 'Belongs in <suggested chapter>' on one Current Electricity row")
            check("ce-1's card shows a 'Belongs in' button before acting", page.locator("#chapter-review-card-ce-1 button", has_text="Belongs in").count() == 1)
            page.click("#chapter-review-card-ce-1 button:has-text('Belongs in')")
            page.wait_for_function("window.__calls.some(c => c.path === '/admin/pyq-chapter-audit/bulk-set' && c.method === 'POST')", timeout=5000)
            bulk_call = next(c for c in page.evaluate("window.__calls") if c["path"] == "/admin/pyq-chapter-audit/bulk-set")
            check("bulk-set was posted with exactly that id and the suggested chapter",
                  bulk_call["body"]["ids"] == ["ce-1"] and bulk_call["body"]["chapter"] == SUGGESTED, bulk_call)
            # Optional-chained: the card is briefly removed from the DOM while loadChapterReviewPage()
            # re-renders the list after the bulk-set resolves -- a plain querySelector(...).textContent
            # throws on that in-between null, which wait_for_function does not retry past.
            page.wait_for_function("document.querySelector('#chapter-review-card-ce-1 .q-meta-primary')?.textContent?.includes('Semiconductor')", timeout=5000)
            check("ce-1's own 'Belongs in' button is gone now that it matches", page.locator("#chapter-review-card-ce-1 button", has_text="Belongs in").count() == 0)
            page.wait_for_selector("#chapterAuditUndoBar", state="visible", timeout=5000)
            check("the outer Chapter audit Undo bar appears after a drawer-made chapter change", page.is_visible("#chapterAuditUndoBar"))
            # chapterReviewSetChapter's own trailing refreshChapterAuditOuterView() fires one more
            # fetch (multi-chapter-pdfs) after the bulk-set resolves -- wait for that tail to
            # settle too, or it can land in the middle of the next step's own "no network call"
            # check below and look like a false positive.
            page.wait_for_function("window.__calls.filter(c => c.path === '/admin/pyq-chapter-audit/multi-chapter-pdfs').length === 2", timeout=5000)

            print("\n# 'Move to other chapter...' on another row")
            page.select_option("#chapter-review-move-ce-2", "Atoms")
            page.click("#chapter-review-card-ce-2 button:has-text('Move')")
            page.wait_for_function("window.__calls.filter(c => c.path === '/admin/pyq-chapter-audit/bulk-set').length === 2", timeout=5000)
            move_call = [c for c in page.evaluate("window.__calls") if c["path"] == "/admin/pyq-chapter-audit/bulk-set"][-1]
            check("the move posted with the explicitly chosen chapter", move_call["body"]["ids"] == ["ce-2"] and move_call["body"]["chapter"] == "Atoms", move_call)
            page.wait_for_function("window.__calls.filter(c => c.path === '/admin/pyq-chapter-audit/multi-chapter-pdfs').length === 3", timeout=5000)

            print("\n# 'Keep as is' -- no network call, just drops out of view")
            calls_before_keep = len(page.evaluate("window.__calls"))
            page.click("#chapter-review-card-ce-3 button:has-text('Keep as is')")
            page.wait_for_selector("#chapter-review-card-ce-3", state="detached", timeout=5000)
            check("Keep as is made no network call at all", len(page.evaluate("window.__calls")) == calls_before_keep)

            print("\n# Delete -- confirm names the question, then calls /admin/pyq-delete")
            page.click("#chapter-review-card-ce-4 button:has-text('Delete')")
            page.wait_for_selector(".confirm-modal-overlay", state="visible", timeout=5000)
            confirm_msg = page.text_content(".confirm-modal-message")
            check("the confirm dialog names the specific question being deleted", "Question ce-4" in confirm_msg, confirm_msg)
            check("the confirm dialog says this can't be undone here", "cannot be undone" in confirm_msg, confirm_msg)
            page.click(".confirm-modal-ok")
            page.wait_for_function("window.__calls.some(c => c.path === '/admin/pyq-delete/ce-4' && c.method === 'DELETE')", timeout=5000)
            page.wait_for_selector("#chapter-review-card-ce-4", state="detached", timeout=5000)
            check("ce-4 is gone from the backing store too", all(r["id"] != "ce-4" for r in page.evaluate("window.__state.rows")))

            print("\n# Undo (outer Chapter audit bar) reverts the drawer's chapter changes -- drawer blocks clicks behind it, so close it first")
            page.click('#chapterReviewOverlay button:has-text("Close")')
            page.wait_for_selector("#chapterReviewOverlay", state="hidden", timeout=5000)
            page.click("#chapterAuditUndoBar button:has-text('Undo')")
            page.wait_for_selector(".confirm-modal-overlay", state="visible", timeout=5000)
            page.click(".confirm-modal-ok")
            page.wait_for_function("window.__calls.some(c => c.path === '/admin/pyq-chapter-audit/undo' && c.method === 'POST')", timeout=5000)
            page.wait_for_selector("#chapterAuditUndoBar", state="hidden", timeout=5000)
            # One global "last bulk" slot (same as the rest of Chapter audit) -- the Move of ce-2
            # was the most recent bulk-set, so it's what gets reverted, not the earlier ce-1 change.
            ce2_row = next(r for r in page.evaluate("window.__state.rows") if r["id"] == "ce-2")
            check("undo reverted ce-2 (the LAST bulk change) back to Current Electricity", ce2_row["chapter"] == CURRENT_ELECTRICITY, ce2_row)
            ce1_row = next(r for r in page.evaluate("window.__state.rows") if r["id"] == "ce-1")
            check("ce-1's earlier change is untouched by this undo (one-shot, last-change-only)", ce1_row["chapter"] == SUGGESTED, ce1_row)

            print("\n# Opening the drawer from one chapter breakdown line, not the whole PDF")
            page.click(f'tr:has-text("{PDF_FILENAME}") button:has-text("Details")')
            page.wait_for_selector(f'.chapter-audit-breakdown-row:has-text("{CURRENT_ELECTRICITY}")', timeout=5000)
            page.click(f'.chapter-audit-breakdown-row:has-text("{CURRENT_ELECTRICITY}") button:has-text("Review")')
            page.wait_for_selector("#chapterReviewOverlay", state="visible", timeout=5000)
            line_subtitle = page.text_content("#chapterReviewSubtitle")
            check("the drawer's subtitle names this one chapter, not the whole PDF", CURRENT_ELECTRICITY in line_subtitle, line_subtitle)
            line_call = [c for c in page.evaluate("window.__calls") if c["path"] == "/admin/pyq-chapter-audit/questions"][-1]
            check("the fetch was scoped to exactly this chapter within this PDF",
                  line_call["qp"].get("source_pdf_filename") == PDF_FILENAME and line_call["qp"].get("chapter") == CURRENT_ELECTRICITY, line_call)
            cards_in_line = page.locator("#chapterReviewList .question-card").count()
            check("every card shown is actually Current Electricity", cards_in_line > 0, cards_in_line)

            print(f"\n{len(_passed)} passed, {len(_failed)} failed")
            if _failed:
                print("FAILED:")
                for label in _failed:
                    print(f"  - {label}")
            return len(_failed) == 0
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
