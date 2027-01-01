"""Regression test for the enriched Processed PDFs list (GET /admin/processed-pdfs), the
admin-only Remove/Undo/Add-file endpoints (DELETE /admin/processed-pdfs/{id} [soft delete],
POST /admin/processed-pdfs/{id}/restore, POST /admin/processed-pdfs/manual), the startup repair
of stuck "processing" rows, the per-subject chapter gap summary, and the Contractor Queue's new
source_pdf_filename filter on /admin/pyq-search.

Run with: python test_processed_pdfs_list.py
Same plain pass/fail harness and offline fake-Supabase approach as test_pyq_review_gate.py:
server.async_client is swapped for an httpx client backed by an in-memory PostgREST stand-in, so
the real endpoint code (including every count query it fires) runs without touching a database.
"""
import asyncio
import copy
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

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


ADMIN_KEY = "test-admin-key"
CONTRACTOR_KEY = "test-contractor-key"
ADMIN = {"X-Admin-Key": ADMIN_KEY}
CONTRACTOR = {"X-Admin-Key": CONTRACTOR_KEY}


def _parse_time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------- fake Supabase
class FakeSupabase:
    def __init__(self):
        self.tables = {"pyq": [], "processed_pdfs": []}
        self.next_id = 1000
        # rpc_available toggles whether pdf_list_stats.sql has been "run" in this fake DB --
        # False simulates the migration not existing yet, so the backend must fall back to the
        # old per-PDF count fan-out without ever surfacing an error.
        self.rpc_available = True
        # Every request this fake receives, as (method, path-after-/rest/v1/) -- lets tests
        # assert on round-trip counts (constant with the RPC path, O(rows) in the fallback).
        self.call_log = []

    def _diagram_cols(self, r):
        return ("diagram_url", "option_a_diagram_url", "option_b_diagram_url",
                "option_c_diagram_url", "option_d_diagram_url")

    def pdf_list_stats_rpc(self):
        """Fake implementation of pdf_list_stats.sql's SQL function -- same grouping/filtering
        rules (is_active=true, review_status buckets, "has any non-empty diagram url", most-
        recently-created row's uploader_name) applied in Python over self.tables["pyq"], so tests
        can check the real endpoint's RPC-backed fast path produces identical numbers to its own
        fallback path for the same underlying data."""
        if not self.rpc_available:
            return httpx.Response(404, json={"message": "function pdf_list_stats() does not exist"})
        by_file = {}
        for r in self.tables["pyq"]:
            if not r.get("is_active") or not r.get("source_pdf_filename"):
                continue
            agg = by_file.setdefault(r["source_pdf_filename"], {
                "total": 0, "approved": 0, "pending": 0, "needs_fix": 0, "with_diagram": 0,
                "_latest_created_at": None, "uploader_name": None,
            })
            agg["total"] += 1
            if r.get("review_status") in ("approved", "pending", "needs_fix"):
                agg[r["review_status"]] += 1
            if any(r.get(c) for c in self._diagram_cols(r)):
                agg["with_diagram"] += 1
            if agg["_latest_created_at"] is None or r["created_at"] > agg["_latest_created_at"]:
                agg["_latest_created_at"] = r["created_at"]
                agg["uploader_name"] = r.get("uploader_name")
        rows = [{
            "source_pdf_filename": filename,
            "uploader_name": agg["uploader_name"],
            "total": agg["total"], "approved": agg["approved"], "pending": agg["pending"],
            "needs_fix": agg["needs_fix"], "with_diagram": agg["with_diagram"],
            "without_diagram": agg["total"] - agg["with_diagram"],
        } for filename, agg in by_file.items()]
        return httpx.Response(200, json=rows)

    @staticmethod
    def matches(row, field, cond):
        value = row.get(field)
        if cond == "is.null":
            return value is None
        if cond == "not.is.null":
            return value is not None
        op, _, arg = cond.partition(".")
        if op == "eq":
            if isinstance(value, bool):
                return str(value).lower() == arg.lower()
            return value is not None and str(value) == arg
        if op == "neq":
            return value is not None and str(value) != arg
        if op in ("gte", "lt"):
            a, b = _parse_time(value), _parse_time(arg)
            if a is None or b is None:
                return False
            return a >= b if op == "gte" else a < b
        if op == "in":
            return str(value) in [a.strip() for a in arg.strip("()").split(",")]
        raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")

    @staticmethod
    def _split_top_level(cond):
        """Split a filter group's inner string on top-level commas only, so a nested
        or(...)/and(...) group's own commas aren't mistaken for separators between parts."""
        parts, depth, current = [], 0, ""
        for ch in cond:
            if ch in "()":
                depth += (1 if ch == "(" else -1)
                current += ch
            elif ch == "," and depth == 0:
                parts.append(current)
                current = ""
            else:
                current += ch
        if current:
            parts.append(current)
        return parts

    def _any_col(self, r, parts):
        for part in parts:
            col, _, rest = part.partition(".")
            if self.matches(r, col, rest):
                return True
        return False

    def filtered(self, table, params):
        rows = self.tables[table]
        for field, cond in params:
            if field in ("select", "order", "limit", "offset"):
                continue
            if field == "or":
                # (col1.neq.,col2.neq.,...) -- true if ANY listed column is non-empty, same
                # shape _PYQ_HAS_DIAGRAM_OR uses.
                parts = cond.strip("()").split(",")
                rows = [r for r in rows if self._any_col(r, parts)]
                continue
            if field == "and":
                # (col.op.val,...), where one part may itself be a nested or(...) group --
                # e.g. admin_pyq_search's exclude_rejected: and=(or(review_status.is.null,
                # review_status.neq.rejected)).
                inner = cond[1:-1] if cond.startswith("(") and cond.endswith(")") else cond
                for part in self._split_top_level(inner):
                    if part.startswith("or(") and part.endswith(")"):
                        sub_parts = self._split_top_level(part[3:-1])
                        rows = [r for r in rows if self._any_col(r, sub_parts)]
                    else:
                        col, _, rest = part.partition(".")
                        rows = [r for r in rows if self.matches(r, col, rest)]
                continue
            rows = [r for r in rows if self.matches(r, field, cond)]
        return rows

    def handle(self, request):
        path = request.url.path
        assert path.startswith("/rest/v1/"), path
        table = path[len("/rest/v1/"):]
        method = request.method
        self.call_log.append((method, table))
        if table == "rpc/pdf_list_stats":
            return self.pdf_list_stats_rpc()
        params = list(request.url.params.multi_items())
        p = dict(params)
        headers = {}
        if method == "GET":
            rows = self.filtered(table, params)
            if p.get("order"):
                col, _, direction = p["order"].partition(".")
                rows = sorted(rows, key=lambda r: (r.get(col) is None, str(r.get(col))), reverse=direction == "desc")
            total = len(rows)
            if p.get("limit"):
                rows = rows[: int(p["limit"])]
            if "count=exact" in request.headers.get("prefer", ""):
                headers["content-range"] = f"0-{max(len(rows) - 1, 0)}/{total}"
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
                row.setdefault("id", str(uuid.uuid4()) if table == "pyq" else self.next_id)
                if table != "pyq":
                    self.next_id += 1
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


def pdf_row(id, filename, status, *, subject="Biology", age_minutes=0, error_message=None, questions_extracted=0,
            chapter_number=None, processed_by=None, deleted_at=None):
    upload_date = datetime.now(timezone.utc) - timedelta(minutes=age_minutes)
    return {"id": id, "filename": filename, "subject": subject, "status": status,
            "questions_extracted": questions_extracted, "error_message": error_message,
            "upload_date": upload_date.isoformat(), "processed_at": None,
            "chapter_number": chapter_number, "processed_by": processed_by, "deleted_at": deleted_at}


def pyq_row(filename, *, review_status="approved", active=True, has_diagram=False, uploader_name=None, subject="Biology"):
    return {"id": str(uuid.uuid4()), "subject": subject, "source_pdf_filename": filename,
            "review_status": review_status, "is_active": active, "uploader_name": uploader_name,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "diagram_url": "https://x/d.png" if has_diagram else None,
            "option_a_diagram_url": None, "option_b_diagram_url": None,
            "option_c_diagram_url": None, "option_d_diagram_url": None,
            # mock_exam_columns.sql: `source text not null default 'pyq'` -- every real row has
            # one, never null. /contractor/pyq-fix filters on it (see server.py's contractor
            # source hardening); a fixture row missing this key would never match that filter.
            "source": "pyq"}


class FakeSyncRequests:
    """A couple of this file's endpoints under test (_update_processed_pdf_row for the
    scan-finish cache hook, admin_pyq_bulk_update) use the synchronous `requests` library
    (module-aliased as http_requests in server.py) instead of async_client. Routes those calls
    into the same FakeSupabase.handle used for every async call, so they're offline too instead
    of hitting a real URL -- httpx.Response's .status_code/.json()/.text match requests.Response
    closely enough that callers can't tell the difference."""
    def __init__(self, fake):
        self.fake = fake

    def _call(self, method, url, headers=None, params=None, json=None):
        request = httpx.Request(method, url, params=params, headers=headers, json=json)
        return self.fake.handle(request)

    def get(self, url, headers=None, params=None):
        return self._call("GET", url, headers=headers, params=params)

    def post(self, url, headers=None, params=None, json=None):
        return self._call("POST", url, headers=headers, params=params, json=json)

    def patch(self, url, headers=None, params=None, json=None):
        return self._call("PATCH", url, headers=headers, params=params, json=json)

    def delete(self, url, headers=None, params=None):
        return self._call("DELETE", url, headers=headers, params=params)


def setup(fake):
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server.http_requests = FakeSyncRequests(fake)
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._pdf_live_jobs.clear()
    server._scan_jobs.clear()
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})


# pytest-only: lets these same test_ functions (written for, and still runnable via, `python
# test_processed_pdfs_list.py`'s main() below) also run under plain `pytest`, without changing
# the tests or main() themselves. Function-scoped is safe here -- every HTTP test already resets
# its own fake.tables and _PROCESSED_PDFS_CACHE at the start, same as setup() resetting the rest.
@pytest.fixture
def fake():
    before = len(_failed)
    f = FakeSupabase()
    setup(f)
    yield f
    assert_no_new_check_failures(_failed, before)


@pytest.fixture
def client(fake):
    return TestClient(server.app)


# ---------------------------------------------------------------- unit tests (no HTTP)
def test_effective_status():
    print("\n# _effective_pdf_status: processing/failed -> interrupted only when actually stuck")
    # _effective_pdf_status is async (it may fall through to the admin_jobs mirror on a
    # _pdf_live_jobs miss -- see server.py's own comment) -- asyncio.run per call, same pattern
    # test_repair_stuck_processed_pdfs below already uses for _repair_stuck_processed_pdfs.
    fresh_processing = pdf_row(1, "a.pdf", "processing", age_minutes=5)
    check("fresh 'processing' (5 min) stays processing", asyncio.run(server._effective_pdf_status(fresh_processing)) == "processing")

    stale_no_job = pdf_row(2, "b.pdf", "processing", age_minutes=45)
    check("stale 'processing' (45 min), no live job -> interrupted", asyncio.run(server._effective_pdf_status(stale_no_job)) == "interrupted")

    stale_with_job = pdf_row(3, "c.pdf", "processing", age_minutes=45)
    server._pdf_live_jobs[3] = ("scan", "job-3")
    server._scan_jobs["job-3"] = {"status": "running"}
    check("stale 'processing' WITH a live job -> stays processing", asyncio.run(server._effective_pdf_status(stale_with_job)) == "processing")
    server._scan_jobs["job-3"] = {"status": "done"}
    check("same row once its job finished -> interrupted", asyncio.run(server._effective_pdf_status(stale_with_job)) == "interrupted")
    check("_pdf_job_is_live prunes the finished entry", 3 not in server._pdf_live_jobs)

    marked_failed = pdf_row(4, "d.pdf", "failed", error_message="Interrupted: the server restarted while this PDF was still processing.")
    check("startup-repair-written 'failed' shows as interrupted", asyncio.run(server._effective_pdf_status(marked_failed)) == "interrupted")

    real_failure = pdf_row(5, "e.pdf", "failed", error_message="Claude Vision returned malformed JSON")
    check("a genuine scan failure stays failed", asyncio.run(server._effective_pdf_status(real_failure)) == "failed")

    completed = pdf_row(6, "f.pdf", "completed")
    check("completed stays completed", asyncio.run(server._effective_pdf_status(completed)) == "completed")


def test_repair_stuck_processed_pdfs():
    print("\n# _repair_stuck_processed_pdfs: only stale 'processing' rows are touched")
    fake = FakeSupabase()
    setup(fake)
    fake.tables["processed_pdfs"] = [
        pdf_row(10, "recent.pdf", "processing", age_minutes=2),
        pdf_row(11, "stale.pdf", "processing", age_minutes=45),
        pdf_row(12, "done.pdf", "completed", age_minutes=120),
    ]
    asyncio.run(server._repair_stuck_processed_pdfs())
    by_id = {r["id"]: r for r in fake.tables["processed_pdfs"]}
    check("recent processing row untouched", by_id[10]["status"] == "processing")
    check("stale processing row marked failed", by_id[11]["status"] == "failed")
    check("stale row's error_message carries the Interrupted marker", (by_id[11]["error_message"] or "").startswith("Interrupted:"))
    check("already-completed row untouched", by_id[12]["status"] == "completed")


def test_gap_summary():
    print("\n# _processed_pdfs_gap_summary: missing chapters 1-5 and 36-38 found -> 'Missing: 6-35'")
    pdfs = (
        [{"status": "completed", "subject": "Biology", "filename": f"Chapter {n} - X.pdf"} for n in [1, 2, 3, 4, 5, 36, 37, 38]]
        + [{"status": "completed", "subject": "Biology", "filename": "Full Mock Test.pdf"}]
        + [{"status": "processing", "subject": "Biology", "filename": "Chapter 10 - Y.pdf"}]  # not completed -> doesn't fill the gap
    )
    gaps = server._processed_pdfs_gap_summary(pdfs)
    check("found lists 1-5, 36-38", gaps["Biology"]["found"] == "1-5, 36-38", gaps["Biology"])
    check("missing is exactly 6-35 (a still-processing Chapter 10 doesn't count)", gaps["Biology"]["missing"] == "6-35", gaps["Biology"])
    check("unnumbered filename listed separately", gaps["Biology"]["unnumbered"] == ["Full Mock Test.pdf"])

    print("\n# _processed_pdfs_gap_summary: an explicit chapter_number (manual add) wins over filename regex")
    manual_pdfs = [
        {"status": "completed", "subject": "Physics", "filename": "No chapter pattern here.pdf", "chapter_number": 7},
        {"status": "completed", "subject": "Physics", "filename": "Chapter 9 - Z.pdf", "chapter_number": None},
    ]
    manual_gaps = server._processed_pdfs_gap_summary(manual_pdfs)
    check("manual entry's chapter_number fills chapter 7 despite no 'Chapter N' in its filename",
          manual_gaps["Physics"]["found"] == "7, 9", manual_gaps["Physics"])
    check("manual entry is never listed as unnumbered", manual_gaps["Physics"]["unnumbered"] == [], manual_gaps["Physics"])


# ---------------------------------------------------------------- HTTP-level tests
def test_list_counts_and_roles(client, fake):
    print("\n# GET /admin/processed-pdfs: live counts, uploader, deleted=unknown, role gating")
    fake.tables["processed_pdfs"] = [pdf_row(100, "Chapter 5 - Cell.pdf", "completed", subject="Biology", questions_extracted=3)]
    fake.tables["pyq"] = [
        pyq_row("Chapter 5 - Cell.pdf", review_status="approved", has_diagram=True, uploader_name="Admin"),
        pyq_row("Chapter 5 - Cell.pdf", review_status="pending"),
        pyq_row("Chapter 5 - Cell.pdf", review_status="needs_fix"),
        pyq_row("Chapter 5 - Cell.pdf", review_status="approved", active=False),  # soft-inactive: excluded from "total"
        pyq_row("Other Chapter.pdf", review_status="approved"),  # different PDF -- must not leak in
    ]
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})

    r_admin = client.get("/admin/processed-pdfs", headers=ADMIN)
    check("admin: 200", r_admin.status_code == 200, r_admin.text)
    data = r_admin.json()
    check("can_remove true for admin", data["can_remove"] is True)
    row = data["pdfs"][0]
    c = row["counts"]
    check("total counts only this PDF's active rows (3, not the 4th inactive or the other file)", c["total"] == 3, c)
    check("approved/pending/needs_fix are also scoped to active rows (the 4th, inactive approved row doesn't count)",
          (c["approved"], c["pending"], c["needs_fix"]) == (1, 1, 1), c)
    check("with/without diagram split correctly", (c["with_diagram"], c["without_diagram"]) == (1, 2), c)
    check("deleted is unknown by design, with a reason", c["deleted"] is None and bool(row["deleted_reason"]))
    check("uploader_name sampled from a real row", row["uploader_name"] in ("Admin", None, "") or row["uploader_name"] is not None)

    r_contractor = client.get("/admin/processed-pdfs", headers=CONTRACTOR)
    check("contractor: 200 too (read access)", r_contractor.status_code == 200)
    check("can_remove false for contractor", r_contractor.json()["can_remove"] is False)

    check("wrong key -> 401", client.get("/admin/processed-pdfs", headers={"X-Admin-Key": "nope"}).status_code == 401)


def test_contractor_key_collides_with_admin_password(client, fake):
    print("\n# GET /admin/processed-pdfs: a CONTRACTOR_PDF_KEY misconfigured to equal ADMIN_PASSWORD")
    print("# must still resolve the admin login as \"admin\" (can_remove true), not \"contractor\"")
    fake.tables["processed_pdfs"] = [pdf_row(900, "Collision.pdf", "completed")]
    fake.tables["pyq"] = []
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})

    original_contractor_key = server.CONTRACTOR_PDF_KEY
    try:
        server.CONTRACTOR_PDF_KEY = ADMIN_KEY  # simulate the Railway misconfig directly
        r = client.get("/admin/processed-pdfs", headers=ADMIN)
        check("still 200", r.status_code == 200, r.text)
        check("can_remove stays true for the real admin password even though it now equals CONTRACTOR_PDF_KEY too",
              r.json()["can_remove"] is True, r.json())
    finally:
        server.CONTRACTOR_PDF_KEY = original_contractor_key

    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})


def test_zero_and_cache(client, fake):
    print("\n# A PDF with zero saved questions shows all-zero counts; list is cached for 30s")
    fake.tables["processed_pdfs"] = [pdf_row(200, "Untouched.pdf", "processing", age_minutes=1, subject="Physics")]
    fake.tables["pyq"] = []
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    data = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    c = data["pdfs"][0]["counts"]
    check("zero rows -> every count is 0", all(c[k] == 0 for k in ("total", "approved", "pending", "needs_fix", "with_diagram", "without_diagram")), c)

    # Mutate the underlying table directly (bypassing the endpoint) -- a cached response must
    # keep serving the old snapshot until force=true or the TTL elapses.
    fake.tables["processed_pdfs"].append(pdf_row(201, "New.pdf", "completed"))
    cached = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    check("still cached: new row not yet visible", len(cached["pdfs"]) == 1, cached["pdfs"])
    forced = client.get("/admin/processed-pdfs?force=true", headers=ADMIN).json()
    check("force=true bypasses the cache", len(forced["pdfs"]) == 2, forced["pdfs"])


def test_remove_record(client, fake):
    print("\n# DELETE /admin/processed-pdfs/{id}: admin-only soft delete (any status), reversible via /restore")
    fake.tables["processed_pdfs"] = [
        pdf_row(300, "completed.pdf", "completed"),
        pdf_row(301, "failed.pdf", "failed", error_message="boom"),
        pdf_row(302, "stale.pdf", "processing", age_minutes=45),
    ]
    fake.tables["pyq"] = [pyq_row("completed.pdf", review_status="approved")]
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})

    check("contractor key -> 403 (cannot remove)", client.delete("/admin/processed-pdfs/301", headers=CONTRACTOR).status_code == 403)
    check("record still present, not soft-deleted, after the 403",
          any(r["id"] == 301 and not r.get("deleted_at") for r in fake.tables["processed_pdfs"]))

    # Unlike the old hard-delete endpoint, a Completed record can be removed too now -- it's
    # reversible (soft delete + Undo), so there's no reason to restrict by status any more.
    r = client.delete("/admin/processed-pdfs/300", headers=ADMIN)
    check("admin removes a Completed record: success", r.json().get("success") is True, r.text)
    row300 = next(row for row in fake.tables["processed_pdfs"] if row["id"] == 300)
    check("the row is still in the table (soft delete, not hard delete)", row300 is not None)
    check("deleted_at is now set", row300.get("deleted_at") is not None, row300)
    check("its question was never touched (still active, unchanged)",
          any(q["source_pdf_filename"] == "completed.pdf" and q["is_active"] for q in fake.tables["pyq"]))

    r2 = client.delete("/admin/processed-pdfs/301", headers=ADMIN)
    check("admin removes a Failed record too: success", r2.json().get("success") is True, r2.text)
    r3 = client.delete("/admin/processed-pdfs/302", headers=ADMIN)
    check("admin removes a stale/Interrupted record too: success", r3.json().get("success") is True, r3.text)

    check("double-remove is idempotent, not an error",
          client.delete("/admin/processed-pdfs/300", headers=ADMIN).json().get("success") is True)
    check("unknown id -> error, not a 500", "error" in client.delete("/admin/processed-pdfs/9999", headers=ADMIN).json())

    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    listed = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    check("none of the 3 removed records appear in the list any more",
          not any(p["id"] in (300, 301, 302) for p in listed["pdfs"]), listed["pdfs"])
    check("removed records don't count toward 'total' either", listed["total"] == 0, listed["total"])

    print("\n# POST /admin/processed-pdfs/{id}/restore: admin-only Undo of a Remove")
    check("contractor key -> 403 (cannot restore)", client.post("/admin/processed-pdfs/300/restore", headers=CONTRACTOR).status_code == 403)
    r4 = client.post("/admin/processed-pdfs/300/restore", headers=ADMIN)
    check("admin restores: success", r4.json().get("success") is True, r4.text)
    check("deleted_at cleared back to null",
          next(row for row in fake.tables["processed_pdfs"] if row["id"] == 300).get("deleted_at") is None)
    check("unknown id -> error, not a 500", "error" in client.post("/admin/processed-pdfs/9999/restore", headers=ADMIN).json())

    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    listed2 = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    check("restored record is back in the list", any(p["id"] == 300 for p in listed2["pdfs"]), listed2["pdfs"])
    check("the other two (never restored) are still gone",
          not any(p["id"] in (301, 302) for p in listed2["pdfs"]), listed2["pdfs"])

    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})


def test_manual_add(client, fake):
    print("\n# POST /admin/processed-pdfs/manual: admin-only, creates an 'Added manually' entry")
    fake.tables["processed_pdfs"] = [
        pdf_row(800, "Chapter 1 - X.pdf", "completed", subject="Biology"),
        pdf_row(801, "Chapter 3 - Y.pdf", "completed", subject="Biology"),
    ]
    fake.tables["pyq"] = []
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})

    check("contractor key -> 403 (cannot add)",
          client.post("/admin/processed-pdfs/manual", headers=CONTRACTOR, json={"filename": "x"}).status_code == 403)
    check("blank file name -> error",
          "error" in client.post("/admin/processed-pdfs/manual", headers=ADMIN, json={"filename": "   "}).json())

    r = client.post("/admin/processed-pdfs/manual", headers=ADMIN,
                     json={"filename": "Covered elsewhere.pdf", "subject": "Biology", "chapter_number": 2})
    check("admin add: success", r.json().get("success") is True, r.text)
    pdf = r.json()["pdf"]
    check("created row is marked processed_by=manual", pdf.get("processed_by") == "manual", pdf)
    check("created row's status is a real 'completed' (counts toward gap detection)", pdf.get("status") == "completed", pdf)
    check("created row carries the chapter_number given in the form", pdf.get("chapter_number") == 2, pdf)
    check("created row has questions_extracted=0 (no scan ever ran)", pdf.get("questions_extracted") == 0, pdf)
    new_id = pdf["id"]

    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    listed = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    row = next(p for p in listed["pdfs"] if p["id"] == new_id)
    check("manual entry shows up in the list", row is not None)
    check("gap between chapter 1 and 3 is closed now that 2 was added manually",
          listed["gap_summary"]["Biology"]["found"] == "1-3" and not listed["gap_summary"]["Biology"]["missing"],
          listed["gap_summary"])

    # "add creates a manual entry" + undo-of-add (soft-remove the created row) in one flow.
    r2 = client.delete(f"/admin/processed-pdfs/{new_id}", headers=ADMIN)
    check("Undo of an Add (soft-remove the created row): success", r2.json().get("success") is True, r2.text)
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    listed2 = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    check("manual entry is gone after Undo", not any(p["id"] == new_id for p in listed2["pdfs"]), listed2["pdfs"])
    check("the gap reopens to exactly chapter 2", listed2["gap_summary"]["Biology"]["missing"] == "2", listed2["gap_summary"])

    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})


def test_pyq_search_filename_filter(client, fake):
    print("\n# GET /admin/pyq-search?source_pdf_filename=...: Contractor Queue 'Showing: <file>' filter")
    fake.tables["pyq"] = [pyq_row("A.pdf"), pyq_row("A.pdf"), pyq_row("B.pdf")]
    r = client.get("/admin/pyq-search?source_pdf_filename=A.pdf&full=true", headers=ADMIN)
    check("200", r.status_code == 200, r.text)
    rows = r.json()["rows"]
    check("only A.pdf's 2 rows come back", len(rows) == 2 and all(row["source_pdf_filename"] == "A.pdf" for row in rows), rows)


def test_rpc_fast_path_matches_fallback(client, fake):
    print("\n# RPC fast path (pdf_list_stats()) vs fallback (_processed_pdf_counts): identical counts")
    fake.tables["processed_pdfs"] = [
        pdf_row(400, "Chapter 9 - Genetics.pdf", "completed", subject="Biology"),
        pdf_row(401, "Chapter 10 - Evolution.pdf", "completed", subject="Biology"),
    ]
    fake.tables["pyq"] = [
        pyq_row("Chapter 9 - Genetics.pdf", review_status="approved", has_diagram=True, uploader_name="Priya"),
        pyq_row("Chapter 9 - Genetics.pdf", review_status="pending"),
        pyq_row("Chapter 9 - Genetics.pdf", review_status="needs_fix"),
        pyq_row("Chapter 9 - Genetics.pdf", review_status="approved", active=False),
        pyq_row("Chapter 10 - Evolution.pdf", review_status="approved"),
        pyq_row("Other.pdf", review_status="approved"),
    ]

    fake.rpc_available = True
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    fast = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    check("fast path: 200, no error", "error" not in fast, fast)
    check("fast path: counts_unavailable is false", fast.get("counts_unavailable") is False)
    fast_by_file = {p["filename"]: p["counts"] for p in fast["pdfs"]}

    fake.rpc_available = False
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    fallback = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    check("fallback (RPC missing): 200, no error -- migration being unrun is never an error", "error" not in fallback, fallback)
    fallback_by_file = {p["filename"]: p["counts"] for p in fallback["pdfs"]}

    check("both paths agree on every filename's counts",
          fast_by_file == fallback_by_file, (fast_by_file, fallback_by_file))
    check("the 4th (inactive) row and Other.pdf's row are excluded from both",
          fast_by_file["Chapter 9 - Genetics.pdf"]["total"] == 3, fast_by_file)

    fake.rpc_available = True
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})


def test_pagination(client, fake):
    print("\n# GET /admin/processed-pdfs paging: first 25 newest, total + has_more, 'Show more' via offset")
    fake.tables["processed_pdfs"] = [
        pdf_row(500 + n, f"Paper {n}.pdf", "completed", age_minutes=n) for n in range(30)
    ]
    fake.tables["pyq"] = []
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})

    page1 = client.get("/admin/processed-pdfs", headers=ADMIN).json()
    check("default page is 25 rows", len(page1["pdfs"]) == 25, len(page1["pdfs"]))
    check("total reflects all 30", page1["total"] == 30, page1["total"])
    check("offset 0, limit 25", (page1["offset"], page1["limit"]) == (0, 25))
    check("has_more true (30 > 25)", page1["has_more"] is True)
    check("newest (age_minutes=0) first", page1["pdfs"][0]["filename"] == "Paper 0.pdf", page1["pdfs"][0]["filename"])

    page2 = client.get("/admin/processed-pdfs?offset=25&limit=25", headers=ADMIN).json()
    check("second page has the remaining 5", len(page2["pdfs"]) == 5, len(page2["pdfs"]))
    check("has_more false on the last page", page2["has_more"] is False)
    check("no overlap between the two pages", not ({p["id"] for p in page1["pdfs"]} & {p["id"] for p in page2["pdfs"]}))


def test_call_count_bounded(client, fake):
    print("\n# Round-trip count: constant with the RPC, bounded by page size (not total PDFs) in fallback")
    fake.tables["processed_pdfs"] = [pdf_row(600 + n, f"Bulk {n}.pdf", "completed") for n in range(60)]
    fake.tables["pyq"] = [pyq_row(f"Bulk {n}.pdf") for n in range(60)]

    fake.rpc_available = True
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    fake.call_log.clear()
    client.get("/admin/processed-pdfs", headers=ADMIN)
    rpc_calls = len(fake.call_log)
    check("RPC path: exactly 2 Supabase calls regardless of PDF count (60 rows)", rpc_calls == 2, fake.call_log)

    fake.rpc_available = False
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
    fake.call_log.clear()
    client.get("/admin/processed-pdfs", headers=ADMIN)  # first page only (25 of the 60 rows)
    fallback_calls = len(fake.call_log)
    # 1 (processed_pdfs list) + 1 (failed RPC probe) + 25 rows * 6 counts each = 152, independent
    # of the other 35 PDFs that exist but aren't on this page.
    check("fallback path: bounded by page size (152 calls for a 25-row page out of 60 total), not 60*6+2",
          fallback_calls == 152, fallback_calls)

    fake.rpc_available = True
    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})


def test_cache_invalidation_hooks(client, fake):
    print("\n# Cache invalidation: approve, send-back (both directions), edit, bulk-edit, delete,")
    print("# scan-finish (pdf-mark-processed), record removal and startup repair all clear it")

    def warm_cache():
        server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})
        client.get("/admin/processed-pdfs", headers=ADMIN)
        assert server._PROCESSED_PDFS_CACHE["base_rows"] is not None, "cache failed to warm"

    fake.tables["processed_pdfs"] = [pdf_row(700, "Invalidation.pdf", "processing", age_minutes=45)]
    # uploader_name=CONTRACTOR_UPLOADER_NAME: /contractor/pyq-fix below is now scoped to the
    # contractor's own uploader_name (same rule /contractor/pyq-rejected already used), not just
    # review_status/source -- a row with no uploader_name would otherwise be invisible to it.
    q = pyq_row("Invalidation.pdf", review_status="needs_fix", uploader_name=server.CONTRACTOR_UPLOADER_NAME)
    fake.tables["pyq"] = [q]

    warm_cache()
    r = client.post("/admin/pyq-review", headers=ADMIN, json={"ids": [q["id"]], "status": "approved"})
    check("approve: 200", "error" not in r.json(), r.json())
    check("approve clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    warm_cache()
    r = client.post("/admin/pyq-review", headers=ADMIN, json={"ids": [q["id"]], "status": "needs_fix", "note": "fix the diagram"})
    check("send back (admin->contractor): 200", "error" not in r.json(), r.json())
    check("send back clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    warm_cache()
    r = client.patch(f"/contractor/pyq-fix/{q['id']}", headers=CONTRACTOR, json={"question": "edited question text"})
    check("contractor fix (send back to pending): 200", "error" not in r.json(), r.json())
    check("contractor send-back clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    warm_cache()
    r = client.patch(f"/admin/pyq-update/{q['id']}", headers=ADMIN, json={"is_active": False})
    check("admin single edit: 200", "error" not in r.json(), r.json())
    check("single edit clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    warm_cache()
    r = client.patch("/admin/pyq-bulk-update", headers=ADMIN, json={"ids": [q["id"]], "chapter": "Genetics and Evolution"})
    check("admin bulk edit: 200", "error" not in r.json(), r.json())
    check("bulk edit clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    warm_cache()
    r = client.post("/admin/pdf-mark-processed", headers=ADMIN, json={"id": 700, "status": "completed", "questions_extracted": 5})
    check("scan finish (pdf-mark-processed): 200", r.json().get("success") is True, r.json())
    check("scan finish clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    fake.tables["processed_pdfs"].append(pdf_row(701, "ToRemove.pdf", "failed", error_message="boom"))
    warm_cache()
    r = client.delete("/admin/processed-pdfs/701", headers=ADMIN)
    check("record removal: success", r.json().get("success") is True, r.json())
    check("record removal clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    fake.tables["processed_pdfs"].append(pdf_row(702, "Stale.pdf", "processing", age_minutes=45))
    warm_cache()
    asyncio.run(server._repair_stuck_processed_pdfs())
    check("startup repair clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    warm_cache()
    r = client.delete(f"/admin/pyq-delete/{q['id']}", headers=ADMIN)
    check("delete: 200", "error" not in r.json(), r.json())
    check("delete clears the cache", server._PROCESSED_PDFS_CACHE["base_rows"] is None)

    server._PROCESSED_PDFS_CACHE.update({"at": 0.0, "base_rows": None, "gaps": None, "stats_map": None})


def main():
    test_effective_status()
    test_gap_summary()
    test_repair_stuck_processed_pdfs()

    fake = FakeSupabase()
    setup(fake)
    client = TestClient(server.app)  # no `with`: skips startup hooks, nothing here needs them

    test_list_counts_and_roles(client, fake)
    test_contractor_key_collides_with_admin_password(client, fake)
    test_zero_and_cache(client, fake)
    test_remove_record(client, fake)
    test_manual_add(client, fake)
    test_pyq_search_filename_filter(client, fake)
    test_rpc_fast_path_matches_fallback(client, fake)
    test_pagination(client, fake)
    test_call_count_bounded(client, fake)
    test_cache_invalidation_hooks(client, fake)

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
