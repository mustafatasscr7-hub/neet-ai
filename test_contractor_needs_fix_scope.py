"""Tests for the contractor's "Needs fix" own-rows-only scoping on contractor-pdf-review.html
(CONTRACTOR_PDF_KEY, verify_contractor_pdf_review) -- GET /contractor/pyq-needs-fix and PATCH
/contractor/pyq-fix/{id} now filter on uploader_name=CONTRACTOR_UPLOADER_NAME (the same rule
/contractor/pyq-rejected already used), not just review_status/source, so a needs_fix row
uploaded by someone else (e.g. "Admin") is never listed or editable from this contractor's queue.

Also covers: a resubmitted fix actually resets review_status back to pending, and that
CONTRACTOR_PDF_KEY still gets 401 on a representative sample of admin-only routes (a regression
check -- this change never widens what the contractor key can reach).

Same offline fake-Supabase approach as test_pyq_stem_check.py. Run with:
  python test_contractor_needs_fix_scope.py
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
import pytest
import server
from conftest import assert_no_new_check_failures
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


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


ADMIN_KEY = "test-admin-key"
CONTRACTOR_KEY = "test-contractor-key"
ADMIN = {"X-Admin-Key": ADMIN_KEY}
CONTRACTOR = {"X-Admin-Key": CONTRACTOR_KEY}


class FakeSupabase:
    def __init__(self):
        self.tables = {"pyq": []}
        self.missing_tables = set()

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
        if table in self.missing_tables:
            return httpx.Response(404, json={"message": f'relation "{table}" does not exist'})
        params = list(request.url.params.multi_items())
        p = dict(params)
        if method == "GET":
            rows = self.filtered(table, params)
            total = len(rows)
            headers = {}
            if "count=exact" in request.headers.get("prefer", ""):
                headers["content-range"] = f"0-{max(total - 1, 0)}/{total}"
            if p.get("limit"):
                rows = rows[: int(p["limit"])]
            return httpx.Response(200, json=copy.deepcopy(rows), headers=headers)
        body = json.loads(request.content or b"null")
        rep = "return=representation" in request.headers.get("prefer", "")
        if method == "PATCH":
            rows = self.filtered(table, params)
            for r in rows:
                r.update(body)
            return httpx.Response(200, json=copy.deepcopy(rows) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


def pyq_row(**extra):
    row = {
        "id": str(uuid.uuid4()), "subject": "Physics", "chapter": "Thermodynamics", "class": 12,
        "year": 2020, "question": "q?", "option_a": "a", "option_b": "b", "option_c": "c",
        "option_d": "d", "correct_answer": "a", "has_diagram": False, "is_active": True,
        "review_status": "needs_fix", "source": "pyq", "uploaded_by": "contractor",
        "uploader_name": None, "review_note": "auto: blank option without picture (audit 2026-12-31)",
    }
    row.update(extra)
    return row


def setup():
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._PYQ_FIX_CYCLE_COLUMNS_STATE["exists"] = False
    # These deliberate auth failures (contractor key against verify_admin) share the brute-force
    # lockout counter by IP with every other key check -- cleared so they never trip it into a
    # 429 that would otherwise shadow the 401 these tests are actually checking for.
    server._admin_login_attempts.clear()
    return fake


CONTRACTOR_NAME = server.CONTRACTOR_UPLOADER_NAME


def test_own_row_is_listed_with_its_note():
    print("\n# GET /contractor/pyq-needs-fix: the contractor's own needs_fix row is listed, with its note")
    fake = setup()
    own_row = pyq_row(uploader_name=CONTRACTOR_NAME, question="blank-option audit row")
    fake.tables["pyq"] = [own_row]
    tc = TestClient(server.app)
    res = tc.get("/contractor/pyq-needs-fix", headers=CONTRACTOR)
    data = res.json()
    check("no error", not data.get("error"), data)
    rows = data.get("rows") or []
    check("exactly the own row is listed", len(rows) == 1 and rows[0]["id"] == own_row["id"], rows)
    check("the audit note is present", rows[0].get("review_note") == "auto: blank option without picture (audit 2026-12-31)", rows)


def test_needs_fix_counts_cover_both_sources_regardless_of_requested_source():
    print("\n# needs_fix_count_pyq/needs_fix_count_mock are both reported, whichever source was requested")
    fake = setup()
    fake.tables["pyq"] = [
        pyq_row(uploader_name=CONTRACTOR_NAME, source="pyq", question="own pyq 1"),
        pyq_row(uploader_name=CONTRACTOR_NAME, source="pyq", question="own pyq 2"),
        pyq_row(uploader_name=CONTRACTOR_NAME, source="mock", mock_name="Mock 1", question="own mock 1"),
        # Another uploader's rows (both sources) must never inflate either count.
        pyq_row(uploader_name="Admin", uploaded_by="admin", source="pyq", question="admin pyq"),
        pyq_row(uploader_name="Admin", uploaded_by="admin", source="mock", mock_name="Mock 1", question="admin mock"),
    ]
    tc = TestClient(server.app)
    data_pyq = tc.get("/contractor/pyq-needs-fix", headers=CONTRACTOR).json()
    check("default (source=pyq) request still reports both counts",
          data_pyq.get("needs_fix_count_pyq") == 2 and data_pyq.get("needs_fix_count_mock") == 1, data_pyq)
    data_mock = tc.get("/contractor/pyq-needs-fix?source=mock", headers=CONTRACTOR).json()
    check("source=mock request reports the identical pair of counts",
          data_mock.get("needs_fix_count_pyq") == 2 and data_mock.get("needs_fix_count_mock") == 1, data_mock)


def test_another_uploaders_row_is_never_listed_or_editable():
    print("\n# Another uploader's needs_fix row (e.g. Admin's) never appears, and can't be fixed from here")
    fake = setup()
    own_row = pyq_row(uploader_name=CONTRACTOR_NAME, question="own row")
    other_row = pyq_row(uploader_name="Admin", uploaded_by="admin", question="someone else's row")
    fake.tables["pyq"] = [own_row, other_row]
    tc = TestClient(server.app)

    res = tc.get("/contractor/pyq-needs-fix", headers=CONTRACTOR)
    rows = res.json().get("rows") or []
    check("only the own row is listed", {r["id"] for r in rows} == {own_row["id"]}, rows)

    res2 = tc.patch(f"/contractor/pyq-fix/{other_row['id']}", json={"option_a": "edited"},
                     headers={**CONTRACTOR, "Content-Type": "application/json"})
    data2 = res2.json()
    check("fixing another uploader's row is refused", isinstance(data2.get("error"), str), data2)
    check("the other uploader's row was never actually touched", other_row["option_a"] == "a", other_row)


def test_send_back_resets_status_to_pending():
    print("\n# PATCH /contractor/pyq-fix/{id}: 'Done - send back for review' resets needs_fix -> pending")
    fake = setup()
    own_row = pyq_row(uploader_name=CONTRACTOR_NAME)
    fake.tables["pyq"] = [own_row]
    tc = TestClient(server.app)
    res = tc.patch(f"/contractor/pyq-fix/{own_row['id']}", json={"option_a": "fixed text"},
                    headers={**CONTRACTOR, "Content-Type": "application/json"})
    data = res.json()
    check("no error", "error" not in data, data)
    check("status reset to pending", own_row["review_status"] == "pending", own_row)
    check("the edited field was saved", own_row["option_a"] == "fixed text", own_row)

    # Idempotency: once it's pending, a second fix attempt on the same id is refused -- it's no
    # longer a needs_fix row at all.
    res2 = tc.patch(f"/contractor/pyq-fix/{own_row['id']}", json={"option_a": "again"},
                     headers={**CONTRACTOR, "Content-Type": "application/json"})
    check("a second fix on an already-pending row is refused", isinstance(res2.json().get("error"), str), res2.json())


def test_contractor_key_still_gets_401_on_admin_only_routes():
    print("\n# Regression: CONTRACTOR_PDF_KEY still gets 401 on a sample of admin-only routes")
    setup()
    tc = TestClient(server.app)
    # Each call is a deliberate auth failure against verify_admin's own brute-force lockout (the
    # contractor key is never the right one there) -- cleared before every single one, not just
    # once up front, since ADMIN_MAX_ATTEMPTS (3) would otherwise trip partway through this list
    # and turn every check after the 3rd into an unrelated 429.
    def admin_route_401(label, method, path, **kw):
        server._admin_login_attempts.clear()
        kw.setdefault("headers", CONTRACTOR)
        res = getattr(tc, method)(path, **kw)
        check(f"{label} -> 401", res.status_code == 401, res.status_code)

    admin_route_401("GET /admin/pyq-stats", "get", "/admin/pyq-stats")
    admin_route_401("GET /admin/contractor-tally", "get", "/admin/contractor-tally")
    admin_route_401("PATCH /admin/pyq-update/{id}", "patch", "/admin/pyq-update/00000000-0000-0000-0000-000000000000",
                     json={"question": "x"}, headers={**CONTRACTOR, "Content-Type": "application/json"})
    admin_route_401("GET /admin/pyq-stem-check-count", "get", "/admin/pyq-stem-check-count")
    admin_route_401("GET /admin/mock-needs-fix", "get", "/admin/mock-needs-fix")

    # The explicitly-allowed contractor routes this feature touches still work with the same key.
    server._admin_login_attempts.clear()
    check("GET /contractor/pyq-needs-fix still works with the contractor key",
          tc.get("/contractor/pyq-needs-fix", headers=CONTRACTOR).status_code == 200)


def main():
    test_own_row_is_listed_with_its_note()
    test_needs_fix_counts_cover_both_sources_regardless_of_requested_source()
    test_another_uploaders_row_is_never_listed_or_editable()
    test_send_back_resets_status_to_pending()
    test_contractor_key_still_gets_401_on_admin_only_routes()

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
