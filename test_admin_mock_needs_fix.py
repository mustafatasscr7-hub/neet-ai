"""Regression test for the admin-pdf-review.html Needs fix queue
(GET /admin/mock-needs-fix, PATCH /admin/mock-needs-fix/{id}).

admin-pdf-review.html authenticates with X-Admin-Key only (verify_admin) -- unlike
contractor-pdf-review.html it has no contractor-key mode at all, so it can't reuse
/contractor/pyq-needs-fix or /contractor/pyq-fix (those are gated on
verify_contractor_pdf_review, a different dependency). These two new admin-key routes are the
admin-side mirror of that flow, sharing the same CONTRACTOR_FIX_COLUMNS/CONTRACTOR_FIXABLE_FIELDS
allowlist and ContractorPyqFix body shape.

Run with: python test_admin_mock_needs_fix.py
Same offline fake-Supabase approach as test_contractor_mock_queue.py / test_pyq_upload_log.py:
server.async_client is swapped for an httpx client backed by an in-memory PostgREST stand-in,
and endpoint coroutines are awaited directly. All question/option text below is synthetic
placeholder text -- never a real NEET/NCERT question.

Covers:
  * GET /admin/mock-needs-fix returns every source=mock review_status=needs_fix row regardless
    of uploaded_by (admin-set rows and contractor-set rows both appear), never a pyq row, and
    reports per-mock/per-subject counts for the picker screen;
  * PATCH /admin/mock-needs-fix/{id} edits fields and resubmits to pending, keeping review_note
    visible;
  * an already-approved row and a non-mock (pyq) row are both rejected server-side, not just
    hidden client-side, and left completely unchanged;
  * uploader_name is included in the selected columns, so admin-pdf-review.html's cards/filter
    (which show every uploader's rows, by design) actually have the data to display and filter;
  * CONTRACTOR_PDF_KEY is rejected on both routes (admin-only, never reachable with the
    contractor key).
"""
import asyncio
import copy
import json
import os
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx
import server
from fastapi.testclient import TestClient

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


ADMIN_KEY = "test-admin-key"
CONTRACTOR_KEY = "test-contractor-key"


class FakeSupabase:
    """Minimal PostgREST stand-in -- same shape as test_contractor_mock_queue.py's."""

    def __init__(self):
        self.tables = {"pyq": []}

    @staticmethod
    def matches(row, field, cond):
        value = row.get(field)
        negate = False
        if cond.startswith("not."):
            negate = True
            cond = cond[len("not."):]
        op, _, arg = cond.partition(".")
        if op == "is":
            result = (value is None) if arg == "null" else (value is not None)
        elif op in ("eq", "neq"):
            value_str = None if value is None else (str(value).lower() if isinstance(value, bool) else str(value))
            matched = value_str is not None and value_str == arg
            result = matched if op == "eq" else (value_str is not None and not matched)
        elif op == "in":
            value_str = None if value is None else str(value)
            result = value_str is not None and value_str in arg.strip("()").split(",")
        else:
            raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")
        return (not result) if negate else result

    def filtered(self, table, params):
        rows = self.tables.get(table, [])
        for field, cond in params:
            if field in ("select", "order", "limit", "offset"):
                continue
            rows = [r for r in rows if self.matches(r, field, cond)]
        return rows

    def handle(self, request):
        path = request.url.path
        assert path.startswith("/rest/v1/"), path
        table = path[len("/rest/v1/"):]
        method = request.method
        params = list(request.url.params.multi_items())
        if method == "GET":
            rows = self.filtered(table, params)
            p = dict(params)
            if p.get("order"):
                cols = p["order"].split(",")

                def sort_key(r):
                    key = []
                    for c in cols:
                        col, _, direction = c.partition(".")
                        key.append((r.get(col) is None, r.get(col)))
                    return key
                try:
                    rows = sorted(rows, key=sort_key)
                except TypeError:
                    pass  # mixed-type sort on a synthetic fixture -- order doesn't matter for these checks
            if p.get("limit"):
                rows = rows[: int(p["limit"])]
            sel = p.get("select", "*")
            if sel != "*":
                cols = sel.split(",")
                rows = [{c: r.get(c) for c in cols} for r in rows]
            return httpx.Response(200, json=copy.deepcopy(rows))
        body = json.loads(request.content or b"null")
        rep = "return=representation" in request.headers.get("prefer", "")
        if method == "PATCH":
            rows = self.filtered(table, params)
            for r in rows:
                r.update(body)
            return httpx.Response(200, json=copy.deepcopy(rows) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


def mock_row(status="needs_fix", *, mock_name="Synthetic Mock 1", mock_position=1,
             subject="Physics", question="Synthetic needs-fix test question", **extra):
    now = datetime.now(timezone.utc).isoformat()
    row = {
        "id": str(uuid.uuid4()), "subject": subject, "chapter": "Synthetic Chapter", "class": 12,
        "year": 2020, "question": question, "option_a": "Synthetic option A", "option_b": "Synthetic option B",
        "option_c": "Synthetic option C", "option_d": "Synthetic option D", "correct_answer": "A",
        "has_diagram": False, "diagram_url": None,
        "option_a_diagram_url": None, "option_b_diagram_url": None, "option_c_diagram_url": None,
        "option_d_diagram_url": None, "is_active": True, "review_status": status,
        "review_note": "Synthetic reviewer note" if status == "needs_fix" else None,
        "uploaded_by": extra.pop("uploaded_by", "admin"), "uploaded_at": now, "batch_id": None,
        "reviewed_at": now, "reviewed_by": "admin", "uploader_name": extra.pop("uploader_name", None),
        "created_at": now, "source": extra.pop("source", "mock"),
        "mock_name": mock_name, "mock_position": mock_position, "source_pdf_filename": None,
    }
    row.update(extra)
    return row


async def _noop_embed(*args, **kwargs):
    pass


def fix_body(**kw):
    return server.ContractorPyqFix(**kw)


async def main():
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server._embed_pyq_row_background = _noop_embed
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY

    # ---- GET /admin/mock-needs-fix: cross-uploader, mock-only, per-mock/subject counts ----
    fake.tables["pyq"] = [
        mock_row("needs_fix", mock_name="Synthetic Mock 1", mock_position=1, subject="Physics",
                 question="Synthetic needs-fix question one", uploaded_by="admin", uploader_name=None),
        mock_row("needs_fix", mock_name="Synthetic Mock 1", mock_position=50, subject="Chemistry",
                 question="Synthetic needs-fix question two", uploaded_by="contractor", uploader_name="Synthetic Contractor"),
        mock_row("needs_fix", mock_name="Synthetic Mock 2", mock_position=100, subject="Biology",
                 question="Synthetic needs-fix question three"),
        mock_row("approved", mock_name="Synthetic Mock 1", mock_position=2, subject="Physics",
                 question="Synthetic approved question -- must not appear"),
        mock_row("needs_fix", mock_name="Synthetic Mock 1", mock_position=3, subject="Physics",
                 question="Synthetic pyq needs-fix -- must not appear", source="pyq"),
    ]
    data = await server.admin_mock_needs_fix(_=None)
    check("returns exactly the 3 mock needs_fix rows", data["total"] == 3, data["total"])
    questions = {r["question"] for r in data["rows"]}
    check("admin-uploaded needs_fix row is included (no uploaded_by filter)",
          "Synthetic needs-fix question one" in questions, questions)
    check("contractor-uploaded needs_fix row is included too",
          "Synthetic needs-fix question two" in questions, questions)
    check("an approved mock row never appears in this queue",
          "Synthetic approved question -- must not appear" not in questions, questions)
    check("a pyq (non-mock) needs_fix row never appears in this queue",
          "Synthetic pyq needs-fix -- must not appear" not in questions, questions)
    mocks_by_name = {m["mock_name"]: m for m in data["mocks"]}
    check("mocks list has one entry per mock_name", set(mocks_by_name) == {"Synthetic Mock 1", "Synthetic Mock 2"}, mocks_by_name)
    check("Synthetic Mock 1 reports total=2 (1 Physics + 1 Chemistry)",
          mocks_by_name["Synthetic Mock 1"]["total"] == 2
          and mocks_by_name["Synthetic Mock 1"]["Physics"] == 1
          and mocks_by_name["Synthetic Mock 1"]["Chemistry"] == 1, mocks_by_name["Synthetic Mock 1"])
    check("Synthetic Mock 2 reports total=1, Biology=1",
          mocks_by_name["Synthetic Mock 2"]["total"] == 1 and mocks_by_name["Synthetic Mock 2"]["Biology"] == 1,
          mocks_by_name["Synthetic Mock 2"])
    # uploader_name must be in the selected columns -- admin-pdf-review.html's cards/filter can't
    # show or group by uploader at all if this field is silently missing from the response.
    rows_by_question = {r["question"]: r for r in data["rows"]}
    check("uploader_name is present for the contractor-uploaded row",
          rows_by_question["Synthetic needs-fix question two"].get("uploader_name") == "Synthetic Contractor",
          rows_by_question["Synthetic needs-fix question two"])
    check("uploader_name is present (as None) for the admin-uploaded row, not just absent from the dict",
          "uploader_name" in rows_by_question["Synthetic needs-fix question one"],
          rows_by_question["Synthetic needs-fix question one"])

    # ---- PATCH /admin/mock-needs-fix/{id}: edit + resubmit, review_note stays ----
    fix_id = str(uuid.uuid4())
    fake.tables["pyq"] = [
        mock_row("needs_fix", mock_name="Synthetic Mock 3", mock_position=10, id=fix_id,
                 question="Synthetic question before fix"),
    ]
    r = await server.admin_mock_needs_fix_update(fix_id, fix_body(question="Synthetic question after fix"), _=None)
    check("edit succeeds", "updated" in r, r)
    saved = next(row for row in fake.tables["pyq"] if row["id"] == fix_id)
    check("the edited field is saved", saved["question"] == "Synthetic question after fix", saved)
    check("status moves back to pending", saved["review_status"] == "pending", saved)
    check("review_note stays attached (not cleared on resubmit)",
          saved["review_note"] == "Synthetic reviewer note", saved)

    # ---- Server-side rejection: approved row and pyq row are both untouchable from here ----
    approved_id = str(uuid.uuid4())
    pyq_id = str(uuid.uuid4())
    fake.tables["pyq"] = [
        mock_row("approved", mock_name="Synthetic Mock 3", mock_position=11, id=approved_id,
                 question="Synthetic already-approved question"),
        mock_row("needs_fix", mock_name="Synthetic Mock 3", mock_position=12, id=pyq_id,
                 question="Synthetic pyq question", source="pyq"),
    ]
    r = await server.admin_mock_needs_fix_update(approved_id, fix_body(question="should not apply"), _=None)
    check("an already-approved row is rejected", "error" in r, r)
    untouched_approved = next(row for row in fake.tables["pyq"] if row["id"] == approved_id)
    check("...and left completely unchanged", untouched_approved["question"] == "Synthetic already-approved question", untouched_approved)

    r = await server.admin_mock_needs_fix_update(pyq_id, fix_body(question="should not apply"), _=None)
    check("a non-mock (pyq) needs_fix row is rejected from this admin mock queue", "error" in r, r)
    untouched_pyq = next(row for row in fake.tables["pyq"] if row["id"] == pyq_id)
    check("...and left completely unchanged", untouched_pyq["question"] == "Synthetic pyq question", untouched_pyq)

    # Invalid id shape never reaches the DB at all.
    r = await server.admin_mock_needs_fix_update("not-a-uuid", fix_body(question="x"), _=None)
    check("an invalid id is rejected before any DB call", "error" in r, r)

    # Empty question text is rejected.
    fake.tables["pyq"] = [mock_row("needs_fix", id=fix_id, mock_name="Synthetic Mock 4", mock_position=1)]
    r = await server.admin_mock_needs_fix_update(fix_id, fix_body(question="   "), _=None)
    check("a blank question is rejected", "error" in r, r)

    # ---- Security: CONTRACTOR_PDF_KEY is rejected on both admin-only routes ----
    client = TestClient(server.app)
    resp = client.get("/admin/mock-needs-fix", headers={"X-Admin-Key": CONTRACTOR_KEY})
    check("contractor key rejected on GET /admin/mock-needs-fix", resp.status_code == 401, resp.status_code)
    resp = client.patch(f"/admin/mock-needs-fix/{fix_id}", headers={"X-Admin-Key": CONTRACTOR_KEY}, json={"question": "x"})
    check("contractor key rejected on PATCH /admin/mock-needs-fix/{id}", resp.status_code == 401, resp.status_code)
    server._admin_login_attempts.clear()  # these deliberate auth failures share the brute-force counter by IP
    resp = client.get("/admin/mock-needs-fix", headers={"X-Admin-Key": ADMIN_KEY})
    check("the real admin key still works", resp.status_code == 200, resp.status_code)

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ok = asyncio.run(main())
    sys.exit(0 if ok else 1)
