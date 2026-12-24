"""Regression test for the "Mock Test questions leaking into the normal PYQ review queue and the
Contractor Queue" bug (admin-pyq-preview.html + /admin/pyq-search, /admin/pyq-review-summary).

Run with: python test_pyq_mock_filter_exclusion.py
Same offline fake-Supabase approach as test_pyq_review_gate.py / test_contractor_mock_queue.py:
server.async_client is swapped for an httpx client backed by an in-memory PostgREST stand-in, and
the real admin_pyq_search/admin_pyq_review_summary code runs against it through the real HTTP
layer (TestClient), not a stub. Unlike test_pyq_review_gate.py's own fake, this one correctly
evaluates a NESTED and=(or(...),or(...)) filter (admin_pyq_search combines the new mock exclusion
and the existing "exclude rejected" or-group this way whenever both apply at once) rather than
just the single flat and=(...) every other existing test file's fake needs.

Covers:
  * /admin/pyq-search with no source/mock_name param -- the normal review list, its search, and
    the admin-side Contractor Queue tab (uploader_name=Contractor&review_status=pending) -- never
    returns a mock row (pyq.source='mock'), for every review status, and even when the search
    text only matches a mock row's own question text;
  * source=mock returns only mock rows, across every mock exam, still respecting the same
    "Any status" exclude-rejected default and explicit review_status filters as the PYQ view;
  * mock_name alone (the pre-existing Mocks-panel drill-down, goToMockScope) still implies mock
    scope without needing the new source param, and still never leaks a PYQ row;
  * a direct id= lookup (the "jump to this question" link) still finds an exact mock row even
    though it would otherwise be excluded by status/source;
  * /admin/pyq-review-summary's pending/needs_fix/rejected/today-uploaded counts and its batch
    list both exclude mock rows;
  * CONTRACTOR_PDF_KEY is rejected on /admin/pyq-search (plain and source=mock) and
    /admin/pyq-review-summary -- the Mock option is exactly as admin-only as the rest of the page.
"""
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
ADMIN = {"X-Admin-Key": ADMIN_KEY}
CONTRACTOR = {"X-Admin-Key": CONTRACTOR_KEY}
CONTRACTOR_UPLOADER = server.CONTRACTOR_UPLOADER_NAME


def _split_top_level(s):
    """Splits a comma-separated PostgREST filter-group string on top-level commas only, so a
    nested "or(...)"/"and(...)" group's own internal commas are never mistaken for the outer
    group's separators."""
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch == "(":
            depth += 1
            cur += ch
        elif ch == ")":
            depth -= 1
            cur += ch
        elif ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur:
        parts.append(cur)
    return parts


class FakeSupabase:
    """Minimal PostgREST stand-in, same base shape as test_pyq_review_gate.py's/
    test_contractor_mock_queue.py's own fakes -- but filtered() recursively evaluates a nested
    and=(or(...),or(...)) group correctly (via _eval below) instead of naively comma-splitting
    the whole and=(...) string, which mishandles a nested or(...)'s own internal commas."""

    def __init__(self):
        self.tables = {"pyq": []}

    @staticmethod
    def _cond(row, field, cond):
        value = row.get(field)
        if cond == "is.null":
            return value is None
        if cond == "not.is.null":
            return value is not None
        op, _, arg = cond.partition(".")
        if op == "eq":
            return value is not None and str(value) == arg
        if op == "neq":
            return value is not None and str(value) != arg
        if op == "ilike":
            value_str = "" if value is None else str(value)
            pattern = arg.strip('"')
            if pattern.startswith("*") and pattern.endswith("*"):
                return pattern[1:-1].lower() in value_str.lower()
            return value_str.lower() == pattern.lower()
        if op == "gte":
            return value is not None and str(value) >= arg
        raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")

    def _eval(self, row, expr):
        """expr is either a bare 'col.op.val' condition or a nested 'or(...)'/'and(...)' group."""
        if expr.startswith("or(") and expr.endswith(")"):
            return any(self._eval(row, p) for p in _split_top_level(expr[3:-1]))
        if expr.startswith("and(") and expr.endswith(")"):
            return all(self._eval(row, p) for p in _split_top_level(expr[4:-1]))
        col, _, cond = expr.partition(".")
        return self._cond(row, col, cond)

    def filtered(self, table, params):
        rows = self.tables[table]
        for field, cond in params:
            if field in ("select", "order", "limit", "offset"):
                continue
            if field in ("and", "or"):
                rows = [r for r in rows if self._eval(r, f"{field}{cond}")]
                continue
            rows = [r for r in rows if self._cond(r, field, cond)]
        return rows

    def handle(self, request):
        path = request.url.path
        assert path.startswith("/rest/v1/"), path
        table = path[len("/rest/v1/"):]
        assert request.method == "GET", f"fake PostgREST: unsupported {request.method}"
        params = list(request.url.params.multi_items())
        p = dict(params)
        rows = self.filtered(table, params)
        total = len(rows)
        headers = {}
        if "count=exact" in request.headers.get("prefer", ""):
            headers["content-range"] = f"0-{max(total - 1, 0)}/{total}"
        if p.get("order"):
            col, _, direction = p["order"].partition(".")
            rows = sorted(rows, key=lambda r: (r.get(col) is None, str(r.get(col))), reverse=direction == "desc")
        offset = int(p.get("offset") or 0)
        rows = rows[offset:]
        if p.get("limit"):
            rows = rows[: int(p["limit"])]
        sel = p.get("select", "*")
        if sel != "*":
            cols = sel.split(",")
            rows = [{c: r.get(c) for c in cols} for r in rows]
        return httpx.Response(200, json=copy.deepcopy(rows), headers=headers)


def pyq_row(status="approved", *, source="pyq", mock_name=None, mock_position=None,
            uploader_name=None, batch_id=None, question="A plain PYQ question?", **extra):
    now = datetime.now(timezone.utc).isoformat()
    row = {
        "id": str(uuid.uuid4()), "subject": "Physics", "chapter": "1", "class": 12, "year": 2020,
        "language": "en", "question": question, "option_a": "a", "option_b": "b", "option_c": "c",
        "option_d": "d", "correct_answer": "a", "has_diagram": False, "diagram_url": None,
        "option_a_diagram_url": None, "option_b_diagram_url": None, "option_c_diagram_url": None,
        "option_d_diagram_url": None, "is_active": True, "review_status": status,
        "review_note": None, "uploaded_by": "contractor" if uploader_name else "admin",
        "uploaded_at": now, "batch_id": batch_id, "reviewed_at": now, "reviewed_by": "Admin",
        "uploader_name": uploader_name, "reject_reason": "Wrong answer" if status == "rejected" else None,
        "rejected_at": now if status == "rejected" else None, "created_at": now,
        "source": source, "mock_name": mock_name, "mock_position": mock_position,
        "source_pdf_filename": None, "auto_pass": None, "resubmitted_at": None,
    }
    row.update(extra)
    return row


def build_fake():
    fake = FakeSupabase()
    rows = {
        # ---- Plain PYQ rows (source="pyq") ----
        "p_pending": pyq_row("pending", uploader_name=CONTRACTOR_UPLOADER,
                              question="pyq pending about rotational dynamics"),
        "p_needs_fix": pyq_row("needs_fix", question="pyq needs fix about thermodynamics"),
        "p_rejected": pyq_row("rejected", question="pyq rejected about optics"),
        "p_approved": pyq_row("approved", question="pyq approved about electrostatics"),
        "p_batch_pending": pyq_row("pending", batch_id="batch-1", question="pyq batch row A"),
        "p_batch_approved": pyq_row("approved", batch_id="batch-1", question="pyq batch row B"),
        # A plain PYQ row whose own TEXT happens to mention a mock exam by name -- must still be
        # treated as a normal pyq row (the exclusion is the source COLUMN, never a text match).
        "p_mentions_mock_in_text": pyq_row("approved", question="Refer to Mock Test-2 style phrasing in this pyq row"),
        # ---- Mock-exam rows (source="mock", mock_exam_columns.sql) ----
        "m_pending": pyq_row("pending", source="mock", mock_name="Mock Test-2", mock_position=34,
                              uploader_name=CONTRACTOR_UPLOADER,
                              question="mock pending unique marker zephyrion"),
        "m_needs_fix": pyq_row("needs_fix", source="mock", mock_name="Mock Test-2", mock_position=10,
                                question="mock needs fix row"),
        "m_rejected": pyq_row("rejected", source="mock", mock_name="Mock Test-2", mock_position=11,
                               question="mock rejected row"),
        "m_approved": pyq_row("approved", source="mock", mock_name="Mock Test-2", mock_position=12,
                               question="mock approved row"),
        "m_other_exam": pyq_row("approved", source="mock", mock_name="Mock Test-3", mock_position=1,
                                 question="mock row from a second exam"),
        "m_batch": pyq_row("approved", source="mock", mock_name="Mock Test-2", mock_position=13,
                            batch_id="batch-1", question="mock row sharing the pyq batch id"),
    }
    fake.tables["pyq"] = list(rows.values())
    return fake, rows


def main():
    fake, rows = build_fake()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    client = TestClient(server.app)

    def search(**params):
        r = client.get("/admin/pyq-search", params=params, headers=ADMIN)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "error" not in data, data
        return data

    def ids_of(data):
        return {r["id"] for r in data["rows"]}

    mock_ids = {rows[k]["id"] for k in rows if k.startswith("m_")}
    pyq_ids = {rows[k]["id"] for k in rows if k.startswith("p_")}

    # ---- The normal review list / its search never return a mock row, for every status ----
    for status in ("pending", "needs_fix", "rejected", "approved"):
        data = search(review_status=status, full="true")
        check(f'/admin/pyq-search?review_status={status} (default source) never returns a mock row',
              not (ids_of(data) & mock_ids), ids_of(data) & mock_ids)

    data = search(full="true")  # "Any status" default (excludes rejected, same as before)
    check('/admin/pyq-search with no filters at all never returns a mock row',
          not (ids_of(data) & mock_ids), ids_of(data) & mock_ids)
    check('...and the plain PYQ rows are all still there',
          pyq_ids - {rows["p_rejected"]["id"]} <= ids_of(data))

    data = search(search="zephyrion", full="true")
    check('searching text that only exists in a mock row\'s question returns nothing',
          data["total"] == 0 and data["rows"] == [], data)

    data = search(search="Mock Test-2", full="true")
    check('a plain pyq row whose own text happens to mention a mock exam name is still returned '
          '(exclusion is the source column, not a text match)',
          rows["p_mentions_mock_in_text"]["id"] in ids_of(data), ids_of(data))
    check('...and still never pulls in a real mock row via the same text match',
          not (ids_of(data) & mock_ids), ids_of(data) & mock_ids)

    # ---- Admin-side Contractor Queue tab (uploader_name=Contractor&review_status=pending) ----
    data = search(uploader_name=CONTRACTOR_UPLOADER, review_status="pending", full="true")
    check('the Contractor Queue (uploader_name=Contractor&review_status=pending) never returns a mock row',
          not (ids_of(data) & mock_ids), ids_of(data) & mock_ids)
    check('...and still returns the contractor\'s own pending pyq row',
          ids_of(data) == {rows["p_pending"]["id"]}, ids_of(data))

    # ---- source=mock: the Mock option -- only mock rows, across every exam ----
    data = search(source="mock", full="true")
    check('source=mock never returns a pyq row', not (ids_of(data) & pyq_ids), ids_of(data) & pyq_ids)
    expected_mock_default = {rows[k]["id"] for k in ("m_pending", "m_needs_fix", "m_approved", "m_other_exam", "m_batch")}
    check('source=mock (default "Any status") returns every non-rejected mock row, across every exam',
          ids_of(data) == expected_mock_default, ids_of(data))

    data = search(source="mock", review_status="rejected", full="true")
    check('source=mock&review_status=rejected returns exactly the rejected mock row',
          ids_of(data) == {rows["m_rejected"]["id"]}, ids_of(data))

    # ---- mock_name alone (pre-existing Mocks-panel drill-down) still implies mock scope ----
    data = search(mock_name="Mock Test-2", full="true")
    expected_named = {rows[k]["id"] for k in ("m_pending", "m_needs_fix", "m_approved", "m_batch")}
    check('mock_name alone (no explicit source) still scopes to that mock\'s rows only',
          ids_of(data) == expected_named, ids_of(data))
    check('...and never includes the other exam\'s row', rows["m_other_exam"]["id"] not in ids_of(data))

    # ---- Direct id= lookup overrides the new default exclusion, same as every other filter ----
    # m_approved (not m_rejected): a rejected row is already excluded by the pre-existing
    # exclude_rejected and-group regardless of id (that is not new, and not this test's concern)
    # -- this isolates the one thing that actually changed here, the new source exclusion.
    r = client.get("/admin/pyq-search", params={"id": rows["m_approved"]["id"], "full": "true"}, headers=ADMIN)
    data = r.json()
    check('a direct id= lookup still finds an otherwise source-excluded mock row',
          ids_of(data) == {rows["m_approved"]["id"]}, data)

    # ---- /admin/pyq-review-summary: counts and batch list exclude mock rows ----
    r = client.get("/admin/pyq-review-summary", headers=ADMIN)
    assert r.status_code == 200, r.text
    summary = r.json()
    check('pending count excludes the mock pending row', summary["pending"] == 2, summary["pending"])
    check('needs_fix count excludes the mock needs_fix row', summary["needs_fix"] == 1, summary["needs_fix"])
    check('rejected count excludes the mock rejected row', summary["rejected"] == 1, summary["rejected"])
    check('today.uploaded excludes every mock row',
          summary["today"]["uploaded"] == len(pyq_ids), summary["today"]["uploaded"])
    batch1 = next((b for b in summary["batches"] if b["batch_id"] == "batch-1"), None)
    check('batch-1 exists in the batch list', batch1 is not None, summary["batches"])
    if batch1:
        check('batch-1\'s row count excludes its mock row (2 pyq rows, not 3)', batch1["count"] == 2, batch1)
        check('batch-1\'s pending/approved split is pyq-only', batch1["pending"] == 1 and batch1["approved"] == 1, batch1)

    # ---- CONTRACTOR_PDF_KEY can reach none of this -- same admin-only gate as before ----
    server._admin_login_attempts.clear()
    for params in ({}, {"source": "mock"}, {"mock_name": "Mock Test-2"}):
        r = client.get("/admin/pyq-search", params=params, headers=CONTRACTOR)
        check(f'contractor key rejected on /admin/pyq-search {params}', r.status_code == 401, r.status_code)
    server._admin_login_attempts.clear()
    r = client.get("/admin/pyq-review-summary", headers=CONTRACTOR)
    check('contractor key rejected on /admin/pyq-review-summary', r.status_code == 401, r.status_code)
    server._admin_login_attempts.clear()

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
