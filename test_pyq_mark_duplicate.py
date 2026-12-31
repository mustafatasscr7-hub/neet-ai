"""Tests for "Mark duplicate" (admin-pyq-preview.html's pending-review card button) and the
payout-table wiring it feeds: POST /admin/pyq-mark-duplicate, the pyq_duplicate_log table it
writes to (create_pyq_duplicate_log.sql), admin_pyq_unreject's revert of that log row, and
_pyq_reject_breakdown/admin_contractor_tally/_pyq_payable_amount's "Duplicates (marked)" column.

Same offline fake-Supabase approach as test_pyq_delete_log.py: server.async_client is swapped for
an httpx client backed by an in-memory PostgREST stand-in. The endpoint, admin_pyq_unreject and
admin_contractor_tally are called directly as coroutines (not through TestClient) wherever a test
needs to await the fire-and-forget log-insert/revert task before asserting on it -- TestClient
tears its own loop down before a created_task is guaranteed to run. The auth/bad-body tests go
through TestClient instead, since the admin-auth check fails before any async body runs.

Run with: python test_pyq_mark_duplicate.py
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
from starlette.requests import Request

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
ADMIN = {"X-Admin-Key": ADMIN_KEY}
CONTRACTOR = server.CONTRACTOR_UPLOADER_NAME


def make_request(peer="203.0.113.5"):
    scope = {"type": "http", "method": "POST", "path": "/admin/pyq-mark-duplicate",
             "query_string": b"", "headers": [], "client": (peer, 51234)}
    return Request(scope)


class FakeSupabase:
    """Minimal PostgREST stand-in -- same shape as test_contractor_mock_queue.py's (eq/neq/in/
    ilike/gte/lt, "not." negation, "or" grouping), plus test_pyq_delete_log.py's missing_tables/
    fail_next injection so a missing pyq_duplicate_log table and a failing insert can both be
    simulated without a real Supabase."""

    def __init__(self):
        self.tables = {"pyq": [], "pyq_duplicate_log": [], "pyq_upload_log": [], "pyq_delete_log": []}
        self.missing_tables = set()
        self.fail_next = {}

    @staticmethod
    def _parse_time(value):
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None

    def matches(self, row, field, cond):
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
        elif op == "ilike":
            value_str = "" if value is None else str(value)
            pattern = arg.lower()
            result = value_str.lower().startswith(pattern[:-1]) if pattern.endswith("*") else value_str.lower() == pattern
        elif op in ("gte", "lt"):
            a, b = self._parse_time(value), self._parse_time(arg)
            result = False if (a is None or b is None) else (a >= b if op == "gte" else a < b)
        else:
            raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")
        return (not result) if negate else result

    def filtered(self, table, params):
        rows = self.tables.get(table, [])
        for field, cond in params:
            if field in ("select", "order", "limit", "offset"):
                continue
            if field == "or":
                parts = cond.strip("()").split(",")

                def any_match(r, parts=parts):
                    for part in parts:
                        col, _, rest = part.partition(".")
                        if self.matches(r, col, rest):
                            return True
                    return False
                rows = [r for r in rows if any_match(r)]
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
        status = self.fail_next.pop((method, table), None)
        if status:
            return httpx.Response(status, json={"message": "injected failure"})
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
            sel = p.get("select", "*")
            if sel != "*":
                cols = sel.split(",")
                rows = [{c: r.get(c) for c in cols} for r in rows]
            return httpx.Response(200, json=copy.deepcopy(rows), headers=headers)
        body = json.loads(request.content or b"null")
        rep = "return=representation" in request.headers.get("prefer", "")
        if method == "POST":
            out = []
            for item in body if isinstance(body, list) else [body]:
                row = dict(item)
                row.setdefault("id", str(uuid.uuid4()))
                row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                self.tables.setdefault(table, []).append(row)
                out.append(row)
            return httpx.Response(201, json=copy.deepcopy(out) if rep else None)
        if method == "PATCH":
            rows = self.filtered(table, params)
            for r in rows:
                r.update(body)
            return httpx.Response(200, json=copy.deepcopy(rows) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


def pyq_row(uploader_name=CONTRACTOR, review_status="pending", **extra):
    row = {
        "id": str(uuid.uuid4()), "uploader_name": uploader_name, "review_status": review_status,
        "subject": "Biology", "language": "en", "question": "q?", "source": "pyq",
        "reject_reason": None, "rejected_at": None, "reviewed": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    row.update(extra)
    return row


def setup():
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server.ADMIN_PASSWORD = ADMIN_KEY
    server._PYQ_FIX_CYCLE_COLUMNS_STATE["exists"] = False
    return fake


def test_mark_single_question_rejects_and_logs():
    print("\n# A single pending question is marked duplicate: rejected + exactly one log row")

    async def body():
        fake = setup()
        row = pyq_row()
        fake.tables["pyq"] = [row]
        result = await server.admin_pyq_mark_duplicate(server.PyqMarkDuplicateRequest(ids=[row["id"]]), make_request(), None)
        await asyncio.sleep(0)  # let the fire-and-forget log-insert task post
        check("no error", "error" not in result, result)
        check("exactly one row updated", len(result.get("updated") or []) == 1, result)
        check("review_status is rejected", result["updated"][0]["review_status"] == "rejected", result)
        check("reject_reason is the fixed manual-duplicate marker",
              result["updated"][0]["reject_reason"] == server.PYQ_MANUAL_DUP_REASON, result)
        log_rows = [l for l in fake.tables["pyq_duplicate_log"] if l.get("pyq_id") == row["id"]]
        check("exactly one duplicate-log row", len(log_rows) == 1, fake.tables["pyq_duplicate_log"])
        check("log row has the uploader and a marked_by",
              log_rows[0].get("uploader") == CONTRACTOR and log_rows[0].get("marked_by") == "203.0.113.5", log_rows)
        check("log row starts active (not reverted)", log_rows[0].get("reverted_at") is None, log_rows)

    asyncio.run(body())


def test_idempotent_no_double_log_row():
    print("\n# Idempotent: marking the same question twice is a no-op the second time, no second log row")

    async def body():
        fake = setup()
        row = pyq_row()
        fake.tables["pyq"] = [row]
        req = server.PyqMarkDuplicateRequest(ids=[row["id"]])
        await server.admin_pyq_mark_duplicate(req, make_request(), None)
        await asyncio.sleep(0)
        result2 = await server.admin_pyq_mark_duplicate(server.PyqMarkDuplicateRequest(ids=[row["id"]]), make_request(), None)
        await asyncio.sleep(0)
        check("second call updates nothing", result2.get("updated") == [], result2)
        check("second call reports it as already rejected", result2.get("already_rejected") == [row["id"]], result2)
        check("still exactly one duplicate-log row",
              len([l for l in fake.tables["pyq_duplicate_log"] if l["pyq_id"] == row["id"]]) == 1, fake.tables["pyq_duplicate_log"])

    asyncio.run(body())


def test_log_insert_failure_never_blocks_reject():
    print("\n# A failing log insert never stops the reject itself")

    async def body():
        fake = setup()
        row = pyq_row()
        fake.tables["pyq"] = [row]
        fake.fail_next[("POST", "pyq_duplicate_log")] = 500
        result = await server.admin_pyq_mark_duplicate(server.PyqMarkDuplicateRequest(ids=[row["id"]]), make_request(), None)
        await asyncio.sleep(0)
        check("reject still succeeds when the log insert fails", len(result.get("updated") or []) == 1, result)
        check("no error surfaced despite the failed log insert", "error" not in result, result)
        check("the failed insert left no log row", fake.tables["pyq_duplicate_log"] == [], fake.tables["pyq_duplicate_log"])

    asyncio.run(body())


def test_missing_log_table_never_blocks_reject():
    print("\n# A missing pyq_duplicate_log table never stops the reject, and the count comes back 0")

    async def body():
        fake = setup()
        row = pyq_row()
        fake.tables["pyq"] = [row]
        fake.missing_tables.add("pyq_duplicate_log")
        result = await server.admin_pyq_mark_duplicate(server.PyqMarkDuplicateRequest(ids=[row["id"]]), make_request(), None)
        await asyncio.sleep(0)
        check("reject succeeds even though the log table doesn't exist", len(result.get("updated") or []) == 1, result)
        count = await server._pyq_duplicate_log_count(CONTRACTOR)
        check("duplicate-log count comes back 0, not an error, when the table is missing", count == 0, count)

    asyncio.run(body())


def test_already_rejected_id_is_skipped_not_remarked():
    print("\n# One of two ids is already rejected (for another reason) -- it's skipped, not re-marked")

    async def body():
        fake = setup()
        already = pyq_row(review_status="rejected", reject_reason="Garbled text")
        fresh = pyq_row()
        fake.tables["pyq"] = [already, fresh]
        result = await server.admin_pyq_mark_duplicate(
            server.PyqMarkDuplicateRequest(ids=[already["id"], fresh["id"]]), make_request(), None)
        await asyncio.sleep(0)
        check("only the fresh id is updated", [r["id"] for r in result["updated"]] == [fresh["id"]], result)
        check("the already-rejected id is reported, not touched", result.get("already_rejected") == [already["id"]], result)
        check("the already-rejected row's original reason is untouched", already["reject_reason"] == "Garbled text", already)
        check("no log row for the already-rejected id",
              not any(l["pyq_id"] == already["id"] for l in fake.tables["pyq_duplicate_log"]), fake.tables["pyq_duplicate_log"])

    asyncio.run(body())


def test_restore_reverts_the_log_row():
    print("\n# Restoring a marked question (admin_pyq_unreject) reverts its log row")

    async def body():
        fake = setup()
        row = pyq_row()
        fake.tables["pyq"] = [row]
        await server.admin_pyq_mark_duplicate(server.PyqMarkDuplicateRequest(ids=[row["id"]]), make_request(), None)
        await asyncio.sleep(0)
        active_before = [l for l in fake.tables["pyq_duplicate_log"] if l["pyq_id"] == row["id"] and l.get("reverted_at") is None]
        check("the log row is active right after marking", len(active_before) == 1, fake.tables["pyq_duplicate_log"])
        unreject_result = await server.admin_pyq_unreject(server.PyqUnrejectRequest(id=row["id"]), None)
        await asyncio.sleep(0)
        check("unreject succeeds", "error" not in unreject_result, unreject_result)
        log_after = [l for l in fake.tables["pyq_duplicate_log"] if l["pyq_id"] == row["id"]]
        check("the log row now has reverted_at set", log_after and log_after[0].get("reverted_at") is not None, log_after)
        count_after_revert = await server._pyq_duplicate_log_count(CONTRACTOR)
        check("the active-mark count drops back to 0 once reverted", count_after_revert == 0, count_after_revert)

    asyncio.run(body())


def test_reject_breakdown_excludes_manual_marks_from_old_bucket():
    print("\n# _pyq_reject_breakdown: a manual-duplicate mark is counted once, not also under the old 'Duplicate' bucket")

    async def body():
        fake = setup()
        now_iso = datetime.now(timezone.utc).isoformat()
        auto_dup_row = pyq_row(review_status="rejected", reject_reason="Duplicate", created_at=now_iso)
        manual_dup_row = pyq_row(review_status="rejected", reject_reason=server.PYQ_MANUAL_DUP_REASON, created_at=now_iso)
        error_row = pyq_row(review_status="rejected", reject_reason="Garbled text", created_at=now_iso)
        fake.tables["pyq"] = [auto_dup_row, manual_dup_row, error_row]
        breakdown = await server._pyq_reject_breakdown(CONTRACTOR)
        check("rejected_errors counts only the plain error, not the manual-duplicate reason",
              breakdown["rejected_errors"] == 1, breakdown)
        check("duplicates_deducted counts only the old-style 'Duplicate' reject, not the manual mark",
              breakdown["duplicates_deducted"] == 1, breakdown)

    asyncio.run(body())


def test_contractor_tally_reports_and_deducts_duplicates_marked():
    print("\n# admin_contractor_tally: duplicates_marked is reported and deducted from payable")

    async def body():
        fake = setup()
        live_row = pyq_row(review_status="approved")
        fake.tables["pyq"] = [live_row]
        fake.tables["pyq_upload_log"] = [{"id": str(uuid.uuid4()), "pyq_id": live_row["id"],
                                           "uploader_name": CONTRACTOR, "has_diagram": False}]
        fake.tables["pyq_duplicate_log"] = [{
            "id": str(uuid.uuid4()), "pyq_id": str(uuid.uuid4()), "uploader": CONTRACTOR,
            "marked_by": "1.2.3.4", "marked_at": datetime.now(timezone.utc).isoformat(), "reverted_at": None,
        }]
        tally = await server.admin_contractor_tally(None)
        row_for_contractor = next(r for r in tally["rows"] if r["uploader_name"] == CONTRACTOR)
        check("duplicates_marked is reported", row_for_contractor["duplicates_marked"] == 1, row_for_contractor)
        check("payable is reduced by the marked duplicate (1 uploaded, 1 marked -> 0 payable)",
              row_for_contractor["payable"] == 0, row_for_contractor)

    asyncio.run(body())


def test_auth_admin_ok_contractor_and_no_key_rejected():
    print("\n# Admin key ok; contractor key and no key are both rejected on the new endpoint")
    fake = setup()
    row = pyq_row()
    fake.tables["pyq"] = [row]
    server.CONTRACTOR_PDF_KEY = "test-contractor-key"
    tc = TestClient(server.app)
    res_no_key = tc.post("/admin/pyq-mark-duplicate", json={"ids": [row["id"]]})
    check("no key -> 401", res_no_key.status_code == 401, res_no_key.status_code)
    res_contractor = tc.post("/admin/pyq-mark-duplicate", json={"ids": [row["id"]]},
                              headers={"X-Admin-Key": server.CONTRACTOR_PDF_KEY})
    check("contractor key -> 401", res_contractor.status_code == 401, res_contractor.status_code)
    res_admin = tc.post("/admin/pyq-mark-duplicate", json={"ids": [row["id"]]}, headers=ADMIN)
    check("admin key -> 200", res_admin.status_code == 200, res_admin.status_code)
    data = res_admin.json()
    check("admin key actually marked it", data.get("updated") and data["updated"][0]["review_status"] == "rejected", data)


def test_bad_bodies_are_plain_string_errors():
    print("\n# Bad bodies are plain string errors, never a crash")
    setup()
    tc = TestClient(server.app)
    res_empty = tc.post("/admin/pyq-mark-duplicate", json={"ids": []}, headers=ADMIN)
    check("empty ids list -> plain string error", isinstance(res_empty.json().get("error"), str), res_empty.json())
    res_bad_uuid = tc.post("/admin/pyq-mark-duplicate", json={"ids": ["not-a-uuid"]}, headers=ADMIN)
    check("invalid id -> plain string error", isinstance(res_bad_uuid.json().get("error"), str), res_bad_uuid.json())


def main():
    test_mark_single_question_rejects_and_logs()
    test_idempotent_no_double_log_row()
    test_log_insert_failure_never_blocks_reject()
    test_missing_log_table_never_blocks_reject()
    test_already_rejected_id_is_skipped_not_remarked()
    test_restore_reverts_the_log_row()
    test_reject_breakdown_excludes_manual_marks_from_old_bucket()
    test_contractor_tally_reports_and_deducts_duplicates_marked()
    test_auth_admin_ok_contractor_and_no_key_rejected()
    test_bad_bodies_are_plain_string_errors()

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
