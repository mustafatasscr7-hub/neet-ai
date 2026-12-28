"""Regression test for the admin-upload review gate's Part 2: moving an ALREADY-uploaded PDF's
admin-attributed, approved rows into the same pending/contractor-style review a fresh review-
gated admin upload now gets (see PyqBulkCreate.hold_for_review in server.py and
test_pyq_review_gate.py's own test_uploads), and undoing that if sent by mistake.

Same offline fake-Supabase approach as test_pyq_review_gate.py/test_pyq_upload_log.py:
server.async_client is an httpx client backed by an in-memory PostgREST stand-in supporting
GET/PATCH with multiple ANDed eq. filters (source_pdf_filename, uploaded_by, review_status,
uploader_name) and POST with resolution=ignore-duplicates (pyq_upload_log's own unique pyq_id
index) -- never a real database.

Run with: python test_pyq_send_to_review.py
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
UNIQUE_COLS = {"pyq_upload_log": "pyq_id"}


class FakeSupabase:
    """Minimal PostgREST stand-in: eq. filtering (AND'd across every param, same as real
    PostgREST), count=exact, return=representation, and resolution=ignore-duplicates (via
    UNIQUE_COLS) for pyq_upload_log -- just enough for the endpoints under test."""

    def __init__(self):
        self.tables = {"pyq": [], "pyq_upload_log": []}
        self.fail_next = {}

    @staticmethod
    def matches(row, field, cond):
        value = row.get(field)
        op, _, arg = cond.partition(".")
        if op == "is" and arg == "null":
            return value is None
        value_str = None if value is None else (str(value).lower() if isinstance(value, bool) else str(value))
        if op == "eq":
            return value_str is not None and value_str == arg
        if op == "neq":
            return value_str is not None and value_str != arg
        if op == "in":
            return value_str is not None and value_str in [a.strip() for a in arg.strip("()").split(",")]
        raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")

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
        status = self.fail_next.pop((method, table), None)
        if status:
            return httpx.Response(status, json={"message": "injected failure"})
        params = list(request.url.params.multi_items())
        p = dict(params)
        if method == "GET":
            rows = self.filtered(table, params)
            if p.get("order"):
                col, _, direction = p["order"].partition(".")
                rows = sorted(rows, key=lambda r: str(r.get(col)), reverse=direction == "desc")
            total = len(rows)
            headers = {}
            if "count=exact" in request.headers.get("prefer", ""):
                headers["content-range"] = f"0-{max(len(rows) - 1, 0)}/{total}"
            offset = int(p.get("offset", 0))
            rows = rows[offset:]
            if p.get("limit"):
                rows = rows[: int(p["limit"])]
            sel = p.get("select", "*")
            if sel != "*":
                cols = sel.split(",")
                rows = [{c: r.get(c) for c in cols} for r in rows]
            return httpx.Response(200, json=copy.deepcopy(rows), headers=headers)
        body = json.loads(request.content or b"null")
        rep = "return=representation" in request.headers.get("prefer", "")
        ignore_dup = "resolution=ignore-duplicates" in request.headers.get("prefer", "")
        if method == "POST":
            out = []
            unique_col = UNIQUE_COLS.get(table)
            existing = {r.get(unique_col) for r in self.tables.setdefault(table, [])} if unique_col else set()
            for item in body if isinstance(body, list) else [body]:
                row = dict(item)
                row.setdefault("id", str(uuid.uuid4()))
                row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                if unique_col and ignore_dup and row.get(unique_col) in existing:
                    continue
                self.tables[table].append(row)
                if unique_col:
                    existing.add(row.get(unique_col))
                out.append(row)
            return httpx.Response(201, json=copy.deepcopy(out) if rep else None)
        if method == "PATCH":
            rows = self.filtered(table, params)
            for r in rows:
                r.update(body)
            sel = p.get("select")
            result = [{c: r.get(c) for c in sel.split(",")} for r in rows] if sel else rows
            return httpx.Response(200, json=copy.deepcopy(result) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


def pyq_row(*, filename, uploaded_by="admin", review_status="approved", uploader_name=None, **extra):
    row = {
        "id": str(uuid.uuid4()), "subject": "Physics", "chapter": "Semiconductor Electronics", "class": 12,
        "year": 2020, "question": f"Q about {filename} {uuid.uuid4().hex[:6]}?", "option_a": "a", "option_b": "b",
        "option_c": "c", "option_d": "d", "correct_answer": "a", "has_diagram": False, "diagram_url": None,
        "option_a_diagram_url": None, "option_b_diagram_url": None, "option_c_diagram_url": None,
        "option_d_diagram_url": None, "is_active": True, "review_status": review_status, "review_note": None,
        "uploaded_by": uploaded_by, "uploader_name": uploader_name, "source_pdf_filename": filename,
        "source": "pyq", "language": "en",
    }
    row.update(extra)
    return row


def setup(rows=()):
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._PYQ_REVIEW_GATE_LAST_SEND = None
    # verify_admin's own 3-strike lockout (ADMIN_MAX_ATTEMPTS) is a module-level dict keyed by
    # IP -- a test that deliberately sends a wrong/contractor key more than twice in a row must
    # never leave a later test's real admin key locked out behind it.
    server._admin_login_attempts.clear()
    server._rate_buckets.clear()
    server._rate_windows.clear()
    fake = FakeSupabase()
    fake.tables["pyq"] = list(rows)
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    client = TestClient(server.app)  # no `with`: skips startup hooks, nothing here needs them
    return client, fake


def test_count_only_matches_admin_approved_rows_for_this_filename():
    print("\n# Count: only admin-uploaded, approved rows for the exact filename -- never a contractor row, a different status, or a different file")
    rows = [
        pyq_row(filename="28 Semiconductor Electronics.pdf"),
        pyq_row(filename="28 Semiconductor Electronics.pdf"),
        pyq_row(filename="28 Semiconductor Electronics.pdf", uploaded_by="contractor", uploader_name=server.CONTRACTOR_UPLOADER_NAME, review_status="pending"),
        pyq_row(filename="28 Semiconductor Electronics.pdf", review_status="pending"),
        pyq_row(filename="04 Laws of Motion.pdf"),
    ]
    client, fake = setup(rows)
    r = client.get("/admin/pyq-send-to-review-count", params={"source_pdf_filename": "28 Semiconductor Electronics.pdf"}, headers=ADMIN).json()
    check("counts exactly the 2 matching rows, not the contractor row, the pending row, or the other PDF's rows", r.get("count") == 2, r)

    r2 = client.get("/admin/pyq-send-to-review-count", params={"source_pdf_filename": "nonexistent.pdf"}, headers=ADMIN).json()
    check("an unknown filename counts 0, not an error", r2.get("count") == 0, r2)

    r3 = client.get("/admin/pyq-send-to-review-count", params={"source_pdf_filename": ""}, headers=ADMIN).json()
    check("an empty filename is rejected", "error" in r3, r3)


def test_send_to_review_moves_only_matching_rows():
    print("\n# Send to review: moves only the matching rows to pending/contractor attribution, leaves everything else exactly as it was")
    target_a = pyq_row(filename="28 Semiconductor Electronics.pdf")
    target_b = pyq_row(filename="28 Semiconductor Electronics.pdf")
    other_file = pyq_row(filename="04 Laws of Motion.pdf")
    already_contractor = pyq_row(filename="28 Semiconductor Electronics.pdf", uploaded_by="contractor",
                                  uploader_name=server.CONTRACTOR_UPLOADER_NAME, review_status="pending")
    already_rejected = pyq_row(filename="28 Semiconductor Electronics.pdf", review_status="rejected")
    rows = [target_a, target_b, other_file, already_contractor, already_rejected]
    client, fake = setup(rows)

    r = client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "28 Semiconductor Electronics.pdf"}, headers=ADMIN).json()
    check("reports exactly 2 affected", r.get("count") == 2, r)

    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    check("target_a is now pending/contractor-attributed",
          by_id[target_a["id"]]["review_status"] == "pending" and by_id[target_a["id"]]["uploaded_by"] == "contractor"
          and by_id[target_a["id"]]["uploader_name"] == server.CONTRACTOR_UPLOADER_NAME, by_id[target_a["id"]])
    check("target_b is now pending/contractor-attributed",
          by_id[target_b["id"]]["review_status"] == "pending" and by_id[target_b["id"]]["uploaded_by"] == "contractor", by_id[target_b["id"]])
    check("the other PDF's row is completely untouched",
          by_id[other_file["id"]]["review_status"] == "approved" and by_id[other_file["id"]]["uploaded_by"] == "admin", by_id[other_file["id"]])
    check("an already-contractor-pending row is untouched (it didn't match the admin+approved filter to begin with)",
          by_id[already_contractor["id"]] == already_contractor, by_id[already_contractor["id"]])
    check("an already-rejected row is untouched",
          by_id[already_rejected["id"]]["review_status"] == "rejected", by_id[already_rejected["id"]])


def test_send_to_review_logs_each_row_for_the_contractor():
    print("\n# Send to review logs every moved row into pyq_upload_log, same as a real contractor upload -- so the payout tally counts it once approved")
    target = pyq_row(filename="03 Motion in a Plane.pdf")
    client, fake = setup([target])
    r = client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "03 Motion in a Plane.pdf"}, headers=ADMIN).json()
    check("send succeeds", r.get("count") == 1, r)
    log_ids = {l.get("pyq_id") for l in fake.tables["pyq_upload_log"]}
    check("the sent row is logged for the contractor", target["id"] in log_ids, fake.tables["pyq_upload_log"])

    # Sending the SAME filename again (e.g. a second accidental click) must never double-log the
    # same row -- it no longer matches (already pending/contractor), so nothing moves, and even if
    # it somehow did, pyq_upload_log's own unique index on pyq_id prevents a second row either way.
    r2 = client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "03 Motion in a Plane.pdf"}, headers=ADMIN).json()
    check("a second send on the same, now-already-pending filename affects nothing", r2.get("count") == 0, r2)
    check("still exactly one log row for this question, never double-counted",
          sum(1 for l in fake.tables["pyq_upload_log"] if l.get("pyq_id") == target["id"]) == 1, fake.tables["pyq_upload_log"])


def test_undo_reverts_exactly_the_sent_rows():
    print("\n# Undo: reverts exactly the rows the last send touched, back to approved/admin, and clears the undo slot")
    target_a = pyq_row(filename="28 Semiconductor Electronics.pdf")
    target_b = pyq_row(filename="28 Semiconductor Electronics.pdf")
    client, fake = setup([target_a, target_b])
    sent = client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "28 Semiconductor Electronics.pdf"}, headers=ADMIN).json()
    check("sent 2", sent.get("count") == 2, sent)

    last = client.get("/admin/pyq-send-to-review-last", headers=ADMIN).json()
    check("undo is available right after a send", last.get("available") is True and last.get("count") == 2
          and last.get("source_pdf_filename") == "28 Semiconductor Electronics.pdf", last)

    undo = client.post("/admin/pyq-undo-send-to-review", headers=ADMIN).json()
    check("undo reverts exactly 2 rows", undo.get("count") == 2, undo)
    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    check("target_a is back to approved/admin, uploader_name cleared",
          by_id[target_a["id"]]["review_status"] == "approved" and by_id[target_a["id"]]["uploaded_by"] == "admin"
          and by_id[target_a["id"]]["uploader_name"] is None, by_id[target_a["id"]])
    check("target_b is back to approved/admin too", by_id[target_b["id"]]["review_status"] == "approved" and by_id[target_b["id"]]["uploaded_by"] == "admin", by_id[target_b["id"]])

    last_after = client.get("/admin/pyq-send-to-review-last", headers=ADMIN).json()
    check("undo slot is cleared after use", last_after.get("available") is False, last_after)

    second_undo = client.post("/admin/pyq-undo-send-to-review", headers=ADMIN).json()
    check("undoing again with nothing left to undo returns a clean error, not a crash", second_undo.get("error") == "Nothing to undo", second_undo)


def test_undo_skips_a_row_a_human_reviewer_already_acted_on():
    print("\n# Undo never reverts a row a human reviewer already approved/rejected/needs-fixed since the send -- only rows still exactly as the send left them")
    target_a = pyq_row(filename="28 Semiconductor Electronics.pdf")
    target_b = pyq_row(filename="28 Semiconductor Electronics.pdf")
    client, fake = setup([target_a, target_b])
    client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "28 Semiconductor Electronics.pdf"}, headers=ADMIN).json()

    # A reviewer approves target_a from the Contractor Queue in the meantime.
    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    by_id[target_a["id"]]["review_status"] = "approved"
    by_id[target_a["id"]]["reviewed"] = True

    undo = client.post("/admin/pyq-undo-send-to-review", headers=ADMIN).json()
    check("undo reports only target_b (target_a no longer matched the pending/contractor precondition)", undo.get("count") == 1, undo)
    check("target_a's own reviewer approval is left completely alone", by_id[target_a["id"]]["review_status"] == "approved", by_id[target_a["id"]])
    check("target_b is reverted to approved/admin", by_id[target_b["id"]]["review_status"] == "approved" and by_id[target_b["id"]]["uploaded_by"] == "admin", by_id[target_b["id"]])


def test_a_second_send_overwrites_the_undo_slot():
    print("\n# Only the LAST send is undoable -- a second send on a different PDF replaces the undo slot entirely")
    a = pyq_row(filename="04 Laws of Motion.pdf")
    b = pyq_row(filename="03 Motion in a Plane.pdf")
    client, fake = setup([a, b])
    client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "04 Laws of Motion.pdf"}, headers=ADMIN).json()
    client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "03 Motion in a Plane.pdf"}, headers=ADMIN).json()

    last = client.get("/admin/pyq-send-to-review-last", headers=ADMIN).json()
    check("the undo slot now points at the SECOND send", last.get("source_pdf_filename") == "03 Motion in a Plane.pdf", last)

    undo = client.post("/admin/pyq-undo-send-to-review", headers=ADMIN).json()
    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    check("undo only reverted the second PDF's row", by_id[b["id"]]["review_status"] == "approved" and by_id[b["id"]]["uploaded_by"] == "admin", by_id[b["id"]])
    check("the first PDF's row stays sent to review -- it's no longer the 'last' send", by_id[a["id"]]["review_status"] == "pending" and by_id[a["id"]]["uploaded_by"] == "contractor", by_id[a["id"]])


def test_contractor_key_rejected_on_every_new_endpoint():
    print("\n# CONTRACTOR_PDF_KEY never works on any of these three admin-only endpoints")
    target = pyq_row(filename="28 Semiconductor Electronics.pdf")
    client, fake = setup([target])
    # verify_admin's own 3-strike lockout would otherwise trip partway through these deliberate
    # back-to-back wrong-key attempts -- cleared before each one, since this test is about auth
    # REJECTION on each endpoint, not about the lockout mechanism itself (covered elsewhere).

    server._admin_login_attempts.clear()
    r1 = client.get("/admin/pyq-send-to-review-count", params={"source_pdf_filename": "28 Semiconductor Electronics.pdf"}, headers=CONTRACTOR)
    check("contractor key rejected on the count endpoint -> 401", r1.status_code == 401, r1.status_code)

    server._admin_login_attempts.clear()
    r2 = client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "28 Semiconductor Electronics.pdf"}, headers=CONTRACTOR)
    check("contractor key rejected on the send endpoint -> 401", r2.status_code == 401, r2.status_code)

    server._admin_login_attempts.clear()
    r3 = client.post("/admin/pyq-undo-send-to-review", headers=CONTRACTOR)
    check("contractor key rejected on the undo endpoint -> 401", r3.status_code == 401, r3.status_code)

    server._admin_login_attempts.clear()
    r4 = client.get("/admin/pyq-send-to-review-last", headers=CONTRACTOR)
    check("contractor key rejected on the last-send status endpoint -> 401", r4.status_code == 401, r4.status_code)

    check("no row was actually touched by any of the rejected attempts",
          fake.tables["pyq"][0]["review_status"] == "approved" and fake.tables["pyq"][0]["uploaded_by"] == "admin", fake.tables["pyq"][0])

    server._admin_login_attempts.clear()
    r5 = client.get("/admin/pyq-send-to-review-count", params={"source_pdf_filename": "28 Semiconductor Electronics.pdf"}, headers={})
    check("no key at all -> 401", r5.status_code == 401, r5.status_code)
    server._admin_login_attempts.clear()


def test_zero_matching_rows_is_a_clean_no_op():
    print("\n# Sending a PDF with nothing left to send is a clean no-op -- never an error, never touches the undo slot")
    unrelated = pyq_row(filename="28 Semiconductor Electronics.pdf", review_status="pending", uploaded_by="contractor")
    client, fake = setup([unrelated])
    r = client.post("/admin/pyq-send-to-review", json={"source_pdf_filename": "28 Semiconductor Electronics.pdf"}, headers=ADMIN).json()
    check("count is 0, not an error", r.get("count") == 0 and "error" not in r, r)
    last = client.get("/admin/pyq-send-to-review-last", headers=ADMIN).json()
    check("the undo slot is left exactly as it was (nothing new to undo)", last.get("available") is False, last)


def main():
    tests = [
        test_count_only_matches_admin_approved_rows_for_this_filename,
        test_send_to_review_moves_only_matching_rows,
        test_send_to_review_logs_each_row_for_the_contractor,
        test_undo_reverts_exactly_the_sent_rows,
        test_undo_skips_a_row_a_human_reviewer_already_acted_on,
        test_a_second_send_overwrites_the_undo_slot,
        test_contractor_key_rejected_on_every_new_endpoint,
        test_zero_matching_rows_is_a_clean_no_op,
    ]
    for t in tests:
        t()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
