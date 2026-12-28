"""Tests for "Delete mock" (admin-pyq-preview.html's Mocks panel):
GET /admin/mock-exams/delete-check and POST /admin/mock-exams/delete in server.py.

Fully offline, same style as test_mock_exams.py (httpx.MockTransport fake Supabase) -- reuses its
mock_question/full_mock/SUBJECT_RANGE helpers and extends its fake with OR-filter support, DELETE,
storage object deletion, and the processed_pdfs/mock_delete_log tables this feature also touches.

Run with: python test_mock_delete.py
"""
import copy
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx
import server
from fastapi.testclient import TestClient

import test_mock_exams as base  # reuses mock_question/full_mock/SUBJECT_RANGE

server.ADMIN_PASSWORD = "test-admin-key"  # pragma: allowlist secret
mock_question = base.mock_question
full_mock = base.full_mock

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


DIAGRAM_PREFIX = f"{server.SUPABASE_URL}/storage/v1/object/public/Q-Daigrams-BIO/"
UUID_TABLES = {"pyq", "mock_results", "mock_test_attempts", "mock_delete_log"}


# ---------------------------------------------------------------- fake Supabase (+storage)
class FakeSupabase:
    def __init__(self):
        self.tables = {t: [] for t in ("pyq", "mock_exams", "mock_results", "mock_test_attempts",
                                        "processed_pdfs", "mock_delete_log")}
        self.storage = {}  # "Q-Daigrams-BIO/<path>" -> True (exists)
        self.next_int = 1

    @staticmethod
    def matches_or(row, or_value):
        """Only the one shape this feature ever sends: (col.in.(v1,v2),col2.in.(v1,v2),...)."""
        for col, vals in re.findall(r"([a-zA-Z_0-9]+)\.in\.\(([^)]*)\)", or_value):
            if str(row.get(col)) in [v.strip() for v in vals.split(",") if v.strip()]:
                return True
        return False

    def matches(self, row, field, cond):
        if field == "or":
            return self.matches_or(row, cond)
        value = row.get(field)
        if cond == "is.null":
            return value is None
        if cond == "not.is.null":
            return value is not None
        op, _, arg = cond.partition(".")
        if op == "eq":
            return value is not None and str(value).lower() == arg.lower() if isinstance(value, bool) else str(value) == arg
        if op == "in":
            return str(value) in [a.strip() for a in arg.strip("()").split(",")]
        raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")

    def filtered(self, table, params):
        rows = self.tables[table]
        for field, cond in params:
            if field in ("select", "order", "limit", "offset", "on_conflict"):
                continue
            rows = [r for r in rows if self.matches(r, field, cond)]
        return rows

    def handle(self, request):
        path = request.url.path
        params = list(request.url.params.multi_items())
        rep = "return=representation" in request.headers.get("prefer", "")
        count_exact = "count=exact" in request.headers.get("prefer", "")

        if path.startswith("/storage/v1/object/"):
            key = path[len("/storage/v1/object/"):]
            if request.method == "DELETE":
                existed = self.storage.pop(key, None) is not None
                return httpx.Response(200 if existed else 404, json=[{"name": key}] if existed else {"message": "not found"})
            raise AssertionError(f"fake storage: unsupported {request.method} {path}")

        assert path.startswith("/rest/v1/"), path
        table = path[len("/rest/v1/"):]
        method = request.method
        if method == "GET":
            rows = self.filtered(table, params)
            if count_exact:
                headers = {"content-range": f"0-0/{len(rows)}"}
            else:
                headers = {}
            p = dict(params)
            if p.get("limit"):
                rows = rows[:int(p["limit"])]
            sel = p.get("select", "*")
            if sel != "*":
                cols = sel.split(",")
                rows = [{c: r.get(c) for c in cols} for r in rows]
            return httpx.Response(200, json=copy.deepcopy(rows), headers=headers)
        body = json.loads(request.content or b"null")
        if method == "POST":
            p = dict(params)
            merge = "resolution=merge-duplicates" in request.headers.get("prefer", "")
            conflict_col = p.get("on_conflict")
            out = []
            for item in body if isinstance(body, list) else [body]:
                row = dict(item)
                if merge and conflict_col and row.get(conflict_col) is not None:
                    existing = next((r for r in self.tables[table] if r.get(conflict_col) == row.get(conflict_col)), None)
                    if existing is not None:
                        existing.update(row)
                        out.append(existing)
                        continue
                if "id" not in row:
                    if table in UUID_TABLES:
                        row["id"] = str(uuid.uuid4())
                    elif table != "mock_exams":
                        row["id"] = self.next_int
                        self.next_int += 1
                row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                if table == "mock_exams":
                    row.setdefault("published", False)
                    row.setdefault("published_at", None)
                self.tables[table].append(row)
                out.append(row)
            return httpx.Response(201, json=copy.deepcopy(out) if rep else None)
        if method == "PATCH":
            rows = self.filtered(table, params)
            for r in rows:
                r.update(body)
            return httpx.Response(200, json=copy.deepcopy(rows) if rep else None)
        if method == "DELETE":
            rows = self.filtered(table, params)
            self.tables[table] = [r for r in self.tables[table] if r not in rows]
            return httpx.Response(200, json=copy.deepcopy(rows) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


def admin_get(client, path):
    return client.get(path, headers={"X-Admin-Key": server.ADMIN_PASSWORD})


def admin_post(client, path, body, key=None):
    return client.post(path, json=body, headers={"X-Admin-Key": key if key is not None else server.ADMIN_PASSWORD})


def setup():
    server._rate_buckets.clear()
    server._rate_windows.clear()
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    return TestClient(server.app), fake


def add_diagram(row, field, path):
    url = DIAGRAM_PREFIX + path
    row[field] = url
    return url


# ---------------------------------------------------------------- delete-check (read-only preview)
def test_delete_check_reports_counts_and_never_writes():
    print("\n# GET delete-check: reports real counts, never deletes anything")
    tc, fake = setup()
    rows = full_mock(fake, "Preview Mock")
    add_diagram(rows[0], "diagram_url", "a.png")
    rows[5]["review_status"] = "pending"
    before = len(fake.tables["pyq"])

    data = admin_get(tc, "/admin/mock-exams/delete-check?mock_name=Preview Mock").json()
    check("no error", not data.get("error"), data)
    check("total is 180", data.get("total") == 180, data)
    check("approved is 179 (one pending)", data.get("approved") == 179, data)
    check("with_diagram is 1", data.get("with_diagram") == 1, data)
    check("attempts/results both 0", data.get("attempts") == 0 and data.get("results") == 0, data)
    check("published is False", data.get("published") is False, data)
    check("raw rows never leak into the response", "rows" not in data, data)
    check("nothing was deleted", len(fake.tables["pyq"]) == before, len(fake.tables["pyq"]))


def test_delete_check_no_such_mock():
    print("\n# GET delete-check: a mock with no rows and no mock_exams row is a plain error")
    tc, fake = setup()
    data = admin_get(tc, "/admin/mock-exams/delete-check?mock_name=Nonexistent").json()
    check("plain string error", isinstance(data.get("error"), str), data)


def test_delete_check_auth():
    print("\n# GET delete-check: admin ok, contractor/no key rejected")
    tc, fake = setup()
    full_mock(fake, "Auth Mock")
    check("no key -> 401", tc.get("/admin/mock-exams/delete-check?mock_name=Auth Mock").status_code == 401)
    check("wrong key -> 401", tc.get("/admin/mock-exams/delete-check?mock_name=Auth Mock", headers={"X-Admin-Key": "nope"}).status_code == 401)
    check("admin key -> 200", admin_get(tc, "/admin/mock-exams/delete-check?mock_name=Auth Mock").status_code == 200)


# ---------------------------------------------------------------- delete: happy path
def test_normal_delete_removes_everything_for_this_mock_only():
    print("\n# POST delete: removes exactly this mock's rows, metadata, diagrams and scan record")
    tc, fake = setup()
    rows = full_mock(fake, "ZZ Delete Target")
    shared_url = add_diagram(rows[0], "diagram_url", "shared.png")
    own_url = add_diagram(rows[1], "diagram_url", "own.png")
    fake.storage["Q-Daigrams-BIO/shared.png"] = True
    fake.storage["Q-Daigrams-BIO/own.png"] = True

    other_rows = full_mock(fake, "Untouched Mock")
    other_rows[2]["diagram_url"] = shared_url  # same image reused on a different mock's question

    fake.tables["mock_exams"].append({"mock_name": "ZZ Delete Target", "title": "ZZ Delete Target", "published": False, "published_at": None})
    fake.tables["processed_pdfs"].append({"id": 1, "filename": "zz.pdf", "subject": "Mock: ZZ Delete Target", "status": "completed", "deleted_at": None})
    fake.tables["processed_pdfs"].append({"id": 2, "filename": "other.pdf", "subject": "Mock: Untouched Mock", "status": "completed", "deleted_at": None})

    res = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "ZZ Delete Target", "confirm": "ZZ Delete Target"})
    data = res.json()
    check("no error", not data.get("error"), data)
    check("success true", data.get("success") is True, data)
    check("deleted_questions is 180", data.get("deleted_questions") == 180, data)
    check("deleted_approved is 180", data.get("deleted_approved") == 180, data)

    remaining_names = {r["mock_name"] for r in fake.tables["pyq"]}
    check("this mock's pyq rows are gone", "ZZ Delete Target" not in remaining_names, remaining_names)
    check("the other mock's 180 rows are untouched", len([r for r in fake.tables["pyq"] if r["mock_name"] == "Untouched Mock"]) == 180)
    check("mock_exams metadata row is gone", not any(m["mock_name"] == "ZZ Delete Target" for m in fake.tables["mock_exams"]))

    check("the unshared diagram was deleted from storage", "Q-Daigrams-BIO/own.png" not in fake.storage)
    check("the shared diagram was NOT deleted (still used by the other mock)", "Q-Daigrams-BIO/shared.png" in fake.storage)

    this_pdf = next(p for p in fake.tables["processed_pdfs"] if p["filename"] == "zz.pdf")
    other_pdf = next(p for p in fake.tables["processed_pdfs"] if p["filename"] == "other.pdf")
    check("this mock's processed_pdfs record is soft-deleted", this_pdf["deleted_at"] is not None, this_pdf)
    check("the other mock's processed_pdfs record is untouched", other_pdf["deleted_at"] is None, other_pdf)

    check("one audit log row written", len(fake.tables["mock_delete_log"]) == 1, fake.tables["mock_delete_log"])
    log_row = fake.tables["mock_delete_log"][0]
    check("audit row has the right mock_name/counts", log_row["mock_name"] == "ZZ Delete Target" and log_row["questions_count"] == 180 and log_row["approved_count"] == 180, log_row)
    check("audit row records who deleted it", bool(log_row.get("deleted_by")), log_row)


# ---------------------------------------------------------------- delete: refusals
def test_wrong_confirmation_refused():
    print("\n# POST delete: confirm text must match the mock name exactly")
    tc, fake = setup()
    full_mock(fake, "Confirm Mock")
    before = len(fake.tables["pyq"])
    data = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "Confirm Mock", "confirm": "wrong"}).json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("nothing was deleted", len(fake.tables["pyq"]) == before)


def test_published_mock_refused():
    print("\n# POST delete: a published mock is refused, told to unpublish first")
    tc, fake = setup()
    rows = full_mock(fake, "Published Mock")
    fake.tables["mock_exams"].append({"mock_name": "Published Mock", "title": "Published Mock", "published": True, "published_at": "2026-01-01T00:00:00Z"})
    data = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "Published Mock", "confirm": "Published Mock"}).json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions unpublish", "unpublish" in data["error"].lower(), data)
    check("nothing was deleted", len(fake.tables["pyq"]) == len(rows))


def test_mock_with_attempts_refused_no_override():
    print("\n# POST delete: student attempts exist -> refused, with the count, no override")
    tc, fake = setup()
    rows = full_mock(fake, "Attempted Mock")
    fake.tables["mock_test_attempts"].append({
        "id": str(uuid.uuid4()), "user_id": str(uuid.uuid4()), "kind": "fixed_mock",
        "mock_name": "Attempted Mock", "question_ids": ["x"], "duration_seconds": 10800,
    })
    data = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "Attempted Mock", "confirm": "Attempted Mock"}).json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions the count", "1" in data["error"], data)
    check("nothing was deleted", len(fake.tables["pyq"]) == len(rows))

    # Even with force-ish repeats, there is no override path -- same refusal every time.
    data2 = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "Attempted Mock", "confirm": "Attempted Mock"}).json()
    check("still refused on a second attempt", isinstance(data2.get("error"), str), data2)


def test_mock_with_results_refused():
    print("\n# POST delete: student results exist -> refused, with the count")
    tc, fake = setup()
    rows = full_mock(fake, "Results Mock")
    fake.tables["mock_results"].append({"id": str(uuid.uuid4()), "user_id": str(uuid.uuid4()), "mock_name": "Results Mock", "score": 500})
    data = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "Results Mock", "confirm": "Results Mock"}).json()
    check("plain string error", isinstance(data.get("error"), str), data)
    check("error mentions the count", "1" in data["error"], data)
    check("nothing was deleted", len(fake.tables["pyq"]) == len(rows))


def test_no_such_mock_refused():
    print("\n# POST delete: a nonexistent mock is a plain string error")
    tc, fake = setup()
    data = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "Ghost Mock", "confirm": "Ghost Mock"}).json()
    check("plain string error", isinstance(data.get("error"), str), data)


def test_contractor_key_rejected():
    print("\n# POST delete: contractor key is rejected")
    tc, fake = setup()
    rows = full_mock(fake, "Contractor Guard Mock")
    contractor_key = os.environ.get("CONTRACTOR_PDF_KEY") or server.CONTRACTOR_PDF_KEY or "contractor-key"
    res = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "Contractor Guard Mock", "confirm": "Contractor Guard Mock"}, key=contractor_key)
    check("contractor key refused (401)", res.status_code == 401, res.status_code)
    check("nothing was deleted", len(fake.tables["pyq"]) == len(rows))


def test_bad_body_is_plain_string_error():
    print("\n# POST delete: missing/blank mock_name is a plain string error, never [object Object]")
    tc, fake = setup()
    data = admin_post(tc, "/admin/mock-exams/delete", {"mock_name": "", "confirm": ""}).json()
    check("plain string error for blank mock_name", isinstance(data.get("error"), str), data)


def main():
    test_delete_check_reports_counts_and_never_writes()
    test_delete_check_no_such_mock()
    test_delete_check_auth()
    test_normal_delete_removes_everything_for_this_mock_only()
    test_wrong_confirmation_refused()
    test_published_mock_refused()
    test_mock_with_attempts_refused_no_override()
    test_mock_with_results_refused()
    test_no_such_mock_refused()
    test_contractor_key_rejected()
    test_bad_body_is_plain_string_error()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
