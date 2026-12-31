"""Regression tests for the PYQ embedding safety net: write-time embedding on every path that
makes a pyq row live or changes its question/option/chapter text, the periodic sweep that catches
whatever write-time still misses, its cross-worker/in-process locking, and the two new admin
endpoints (+dashboard counter, tested separately in test-pyq-embeddings-status.js).

Same offline fake-Supabase approach as test_pyq_chapter_audit.py: server.async_client is an httpx
client backed by an in-memory PostgREST stand-in, and server.get_embedding is monkeypatched to a
fake async function -- never a real database or a real OpenAI call.

Run with: python test_pyq_embedding_safety_net.py
"""
import asyncio
import copy
import json
import os
import sys
import time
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


class FakeSupabase:
    """PostgREST stand-in -- eq./neq./in./is.null/not.is.null single-field filters (AND'd across
    every param, same as real PostgREST), count=exact, return=representation. Same shape as
    test_pyq_chapter_audit.py's own FakeSupabase."""

    def __init__(self):
        self.tables = {"pyq": [], "question_reports": []}

    @staticmethod
    def matches_one(row, field, cond):
        if cond == "not.is.null":
            return row.get(field) is not None
        value = row.get(field)
        op, _, arg = cond.partition(".")
        if op == "is" and arg == "null":
            return value is None
        value_str = None if value is None else (str(value).lower() if isinstance(value, bool) else str(value))
        if op == "eq":
            return value_str is not None and value_str == arg
        if op == "neq":
            return value_str is None or value_str != arg
        if op == "in":
            return value_str is not None and value_str in [a.strip() for a in arg.strip("()").split(",")]
        raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")

    def filtered(self, table, params):
        rows = self.tables.get(table, [])
        for field, cond in params:
            if field in ("select", "order", "limit", "offset"):
                continue
            rows = [r for r in rows if self.matches_one(r, field, cond)]
        return rows

    def handle(self, request):
        path = request.url.path
        assert path.startswith("/rest/v1/"), path
        table = path[len("/rest/v1/"):]
        method = request.method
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
        if method == "PATCH":
            rows = self.filtered(table, params)
            for r in rows:
                r.update(body)
            sel = p.get("select")
            result = [{c: r.get(c) for c in sel.split(",")} for r in rows] if sel else rows
            return httpx.Response(200, json=copy.deepcopy(result) if rep else None)
        if method == "POST":
            items = body if isinstance(body, list) else [body]
            for item in items:
                item.setdefault("id", str(uuid.uuid4()))
            self.tables.setdefault(table, []).extend(items)
            return httpx.Response(200, json=copy.deepcopy(items) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


class FakeSyncRequests:
    """admin_pyq_bulk_update uses the synchronous `requests` library (module-aliased as
    http_requests in server.py) instead of async_client -- same fake wrapper as
    test_processed_pdfs_list.py's own FakeSyncRequests, routing those calls into the same
    FakeSupabase.handle used for every async call."""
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


class FakeRedis:
    """Just enough of redis.asyncio.Redis for the SET NX EX / Lua compare-and-delete idiom this
    file's locks use -- no TTL expiry simulated (tests don't run long enough to need it)."""

    def __init__(self):
        self.store = {}

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def eval(self, script, numkeys, key, token):
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0

    async def aclose(self):
        pass


def pyq_row(*, subject="Physics", chapter="Laws of Motion", review_status="approved",
            is_active=True, embedding=None, **extra):
    row = {
        "id": str(uuid.uuid4()), "subject": subject, "chapter": chapter,
        "question": f"What is the value of Q {uuid.uuid4().hex[:8]}?", "option_a": "a", "option_b": "b",
        "option_c": "c", "option_d": "d", "correct_answer": "a", "is_active": is_active,
        "review_status": review_status, "uploaded_by": "admin", "uploader_name": None,
        "source": "pyq", "language": "en", "embedding": embedding, "auto_pass": None,
        "auto_reasons": None, "auto_checked_at": None, "auto_approved": None, "auto_sampled": None,
    }
    row.update(extra)
    return row


_embed_calls = []


async def fake_embedding(text):
    _embed_calls.append(text)
    return [0.1, 0.2, 0.3]


class FailNTimes:
    """Fake embedding provider that raises for its first N calls, then succeeds -- used to drive
    the sweep's consecutive-error-stops-early behavior deterministically."""

    def __init__(self, n):
        self.n = n
        self.calls = 0

    async def __call__(self, text):
        self.calls += 1
        if self.calls <= self.n:
            raise RuntimeError("provider down")
        return [0.9, 0.9, 0.9]


def setup(rows=(), redis=None):
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._admin_login_attempts.clear()
    server._rate_buckets.clear()
    server._rate_windows.clear()
    server.get_embedding = fake_embedding
    server._PYQ_AUTO_COLUMNS_STATE["exists"] = True
    server._PYQ_FIX_CYCLE_COLUMNS_STATE["exists"] = True
    server._PYQ_REVIEW_GATE_LAST_SEND = None
    server._pyq_embed_sweep_local_lock = asyncio.Lock()
    server._PYQ_EMBED_SWEEP_LAST_RUN = None
    server.redis_client = redis
    server._redis_consecutive_failures = 0
    server._redis_breaker_open_until = 0.0
    _embed_calls.clear()
    fake = FakeSupabase()
    fake.tables["pyq"] = list(rows)
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server.http_requests = FakeSyncRequests(fake)
    client = TestClient(server.app)  # no `with`: skips startup hooks (and the sweep loop)
    return client, fake


def by_id(fake, row_id):
    return next(r for r in fake.tables["pyq"] if r["id"] == row_id)


# ---------- Write-time: /admin/pyq-review (approve) ----------

def test_pyq_review_approve_fills_missing_embedding():
    print("\n# POST /admin/pyq-review (approve): a row with no embedding gets one")
    row = pyq_row(review_status="pending", embedding=None)
    client, fake = setup([row])
    r = client.post("/admin/pyq-review", json={"ids": [row["id"]], "status": "approved"}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)  # let the fire-and-forget background task run
    check("embedding filled", by_id(fake, row["id"])["embedding"] == [0.1, 0.2, 0.3], by_id(fake, row["id"]))


def test_pyq_review_approve_leaves_existing_embedding_alone():
    print("\n# POST /admin/pyq-review (approve): a row that already has one is never re-embedded")
    row = pyq_row(review_status="pending", embedding=[0.5, 0.5, 0.5])
    client, fake = setup([row])
    before_calls = len(_embed_calls)
    r = client.post("/admin/pyq-review", json={"ids": [row["id"]], "status": "approved"}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)
    check("no new embedding call", len(_embed_calls) == before_calls, _embed_calls)
    check("embedding unchanged", by_id(fake, row["id"])["embedding"] == [0.5, 0.5, 0.5], by_id(fake, row["id"]))


def test_pyq_review_needs_fix_never_touches_embedding():
    print("\n# POST /admin/pyq-review (needs_fix): never touches embedding -- row isn't going live")
    row = pyq_row(review_status="pending", embedding=None)
    client, fake = setup([row])
    r = client.post("/admin/pyq-review", json={"ids": [row["id"]], "status": "needs_fix", "note": "fix it"}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)
    check("embedding still null", by_id(fake, row["id"])["embedding"] is None, by_id(fake, row["id"]))


def test_pyq_review_approve_provider_failure_still_succeeds():
    print("\n# POST /admin/pyq-review (approve): embedding provider failure never fails the save")
    row = pyq_row(review_status="pending", embedding=None)
    client, fake = setup([row])
    server.get_embedding = FailNTimes(999)
    r = client.post("/admin/pyq-review", json={"ids": [row["id"]], "status": "approved"}, headers=ADMIN)
    check("200 OK despite provider failure", r.status_code == 200, r.text)
    check("row was still approved", by_id(fake, row["id"])["review_status"] == "approved", by_id(fake, row["id"]))
    time.sleep(0.05)
    check("embedding stays null, not partially written", by_id(fake, row["id"])["embedding"] is None, by_id(fake, row["id"]))


# ---------- Write-time: /admin/pyq-update (text edit) ----------

def test_pyq_update_text_edit_always_regenerates_embedding():
    print("\n# PATCH /admin/pyq-update: editing question text always regenerates the embedding")
    row = pyq_row(review_status="approved", embedding=[0.5, 0.5, 0.5])
    client, fake = setup([row])
    before_calls = len(_embed_calls)
    r = client.patch(f"/admin/pyq-update/{row['id']}", json={"question": "A brand new question?"}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)
    check("embedding call happened", len(_embed_calls) == before_calls + 1, _embed_calls)
    check("embedding refreshed", by_id(fake, row["id"])["embedding"] == [0.1, 0.2, 0.3], by_id(fake, row["id"]))


def test_pyq_update_chapter_edit_regenerates_embedding():
    print("\n# PATCH /admin/pyq-update: editing chapter (part of the embed text) also regenerates")
    row = pyq_row(review_status="approved", embedding=[0.5, 0.5, 0.5])
    client, fake = setup([row])
    r = client.patch(f"/admin/pyq-update/{row['id']}", json={"chapter": "Gravitation"}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)
    check("embedding refreshed", by_id(fake, row["id"])["embedding"] == [0.1, 0.2, 0.3], by_id(fake, row["id"]))


def test_pyq_update_reactivate_ensures_missing_embedding():
    print("\n# PATCH /admin/pyq-update: is_active false->true on an approved row fills a missing embedding")
    row = pyq_row(review_status="approved", is_active=False, embedding=None)
    client, fake = setup([row])
    r = client.patch(f"/admin/pyq-update/{row['id']}", json={"is_active": True}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)
    check("embedding filled", by_id(fake, row["id"])["embedding"] == [0.1, 0.2, 0.3], by_id(fake, row["id"]))


def test_pyq_update_reactivate_pending_row_does_not_embed():
    print("\n# PATCH /admin/pyq-update: is_active true on a still-PENDING row doesn't embed (not live)")
    row = pyq_row(review_status="pending", is_active=False, embedding=None)
    client, fake = setup([row])
    r = client.patch(f"/admin/pyq-update/{row['id']}", json={"is_active": True}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)
    check("embedding still null", by_id(fake, row["id"])["embedding"] is None, by_id(fake, row["id"]))


def test_pyq_update_other_field_edit_does_not_touch_embedding():
    print("\n# PATCH /admin/pyq-update: editing correct_answer alone leaves embedding untouched")
    row = pyq_row(review_status="approved", embedding=[0.5, 0.5, 0.5])
    client, fake = setup([row])
    before_calls = len(_embed_calls)
    r = client.patch(f"/admin/pyq-update/{row['id']}", json={"correct_answer": "b"}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)
    check("no embedding call", len(_embed_calls) == before_calls, _embed_calls)
    check("embedding unchanged", by_id(fake, row["id"])["embedding"] == [0.5, 0.5, 0.5], by_id(fake, row["id"]))


# ---------- Write-time: /admin/pyq-bulk-update ----------

def test_pyq_bulk_update_chapter_refreshes_every_row():
    print("\n# PATCH /admin/pyq-bulk-update: chapter change refreshes embeddings for every row, approved or not")
    r1 = pyq_row(review_status="approved", embedding=[0.1, 0.1, 0.1])
    r2 = pyq_row(review_status="pending", embedding=None)
    client, fake = setup([r1, r2])
    resp = client.patch("/admin/pyq-bulk-update", json={"ids": [r1["id"], r2["id"]], "chapter": "Gravitation"}, headers=ADMIN)
    check("200 OK", resp.status_code == 200, resp.text)
    check("row 1 embedding refreshed", by_id(fake, r1["id"])["embedding"] == [0.1, 0.2, 0.3], by_id(fake, r1["id"]))
    check("row 2 (pending) embedding filled too", by_id(fake, r2["id"])["embedding"] == [0.1, 0.2, 0.3], by_id(fake, r2["id"]))
    check("chapter actually updated", by_id(fake, r1["id"])["chapter"] == "Gravitation", by_id(fake, r1["id"]))


def test_pyq_bulk_update_is_active_true_ensures_missing_only_for_approved():
    print("\n# PATCH /admin/pyq-bulk-update: is_active=true ensures a missing embedding, approved rows only")
    approved = pyq_row(review_status="approved", is_active=False, embedding=None)
    pending = pyq_row(review_status="pending", is_active=False, embedding=None)
    client, fake = setup([approved, pending])
    resp = client.patch("/admin/pyq-bulk-update", json={"ids": [approved["id"], pending["id"]], "is_active": True}, headers=ADMIN)
    check("200 OK", resp.status_code == 200, resp.text)
    time.sleep(0.05)
    check("approved row embedding filled", by_id(fake, approved["id"])["embedding"] == [0.1, 0.2, 0.3], by_id(fake, approved["id"]))
    check("pending row embedding still null", by_id(fake, pending["id"])["embedding"] is None, by_id(fake, pending["id"]))


def test_pyq_bulk_update_chapter_and_deactivate_combined():
    print("\n# PATCH /admin/pyq-bulk-update: chapter + is_active=false together -- both follow-ups run, neither crashes")
    row = pyq_row(review_status="approved", embedding=[0.1, 0.1, 0.1])
    client, fake = setup([row])
    resp = client.patch("/admin/pyq-bulk-update", json={"ids": [row["id"]], "chapter": "Gravitation", "is_active": False}, headers=ADMIN)
    check("200 OK (no crash)", resp.status_code == 200, resp.text)
    updated = by_id(fake, row["id"])
    check("chapter updated", updated["chapter"] == "Gravitation", updated)
    check("is_active set false", updated["is_active"] is False, updated)
    check("embedding still refreshed despite is_active=false", updated["embedding"] == [0.1, 0.2, 0.3], updated)


def test_pyq_bulk_update_deactivate_never_touches_embedding():
    print("\n# PATCH /admin/pyq-bulk-update: is_active=false never touches embedding")
    row = pyq_row(review_status="approved", embedding=[0.4, 0.4, 0.4])
    client, fake = setup([row])
    before_calls = len(_embed_calls)
    resp = client.patch("/admin/pyq-bulk-update", json={"ids": [row["id"]], "is_active": False}, headers=ADMIN)
    check("200 OK", resp.status_code == 200, resp.text)
    check("no embedding call", len(_embed_calls) == before_calls, _embed_calls)
    check("embedding unchanged", by_id(fake, row["id"])["embedding"] == [0.4, 0.4, 0.4], by_id(fake, row["id"]))


# ---------- Write-time: auto-check / auto-approve-all ----------

def test_auto_check_fills_embedding_when_it_auto_approves():
    print("\n# POST /admin/pyq-auto-check: a row it auto-approves gets its missing embedding filled")
    saved_enabled, saved_rate = server.AUTO_APPROVE_ENABLED, server.AUTO_APPROVE_SAMPLE_RATE
    server.AUTO_APPROVE_ENABLED, server.AUTO_APPROVE_SAMPLE_RATE = True, 0.0
    try:
        row = pyq_row(review_status="pending", embedding=None, has_diagram=False, diagram_url=None,
                       option_a_diagram_url=None, option_b_diagram_url=None, option_c_diagram_url=None,
                       option_d_diagram_url=None)
        client, fake = setup([row])
        r = client.post("/admin/pyq-auto-check", headers=ADMIN)
        check("200 OK", r.status_code == 200, r.text)
        time.sleep(0.05)
        updated = by_id(fake, row["id"])
        check("row was auto-approved", updated["review_status"] == "approved", updated)
        check("embedding filled", updated["embedding"] == [0.1, 0.2, 0.3], updated)
    finally:
        server.AUTO_APPROVE_ENABLED, server.AUTO_APPROVE_SAMPLE_RATE = saved_enabled, saved_rate


def test_auto_check_recheck_mode_never_embeds():
    print("\n# POST /admin/pyq-auto-check?recheck=true: never approves, never embeds (allow_approve=False)")
    row = pyq_row(review_status="pending", embedding=None, has_diagram=False, diagram_url=None,
                   option_a_diagram_url=None, option_b_diagram_url=None, option_c_diagram_url=None,
                   option_d_diagram_url=None)
    client, fake = setup([row])
    r = client.post("/admin/pyq-auto-check?recheck=true", headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    time.sleep(0.05)
    check("still pending", by_id(fake, row["id"])["review_status"] == "pending", by_id(fake, row["id"]))
    check("embedding still null", by_id(fake, row["id"])["embedding"] is None, by_id(fake, row["id"]))


def test_auto_approve_all_fills_missing_embeddings():
    print("\n# POST /admin/pyq-auto-approve-all: fills a missing embedding for every row it approves")
    row = pyq_row(review_status="pending", embedding=None, auto_pass=True)
    client, fake = setup([row])
    r = client.post("/admin/pyq-auto-approve-all", json={"expected_count": 1}, headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    check("approved 1", r.json().get("approved") == 1, r.text)
    time.sleep(0.05)
    updated = by_id(fake, row["id"])
    check("row approved", updated["review_status"] == "approved", updated)
    check("embedding filled", updated["embedding"] == [0.1, 0.2, 0.3], updated)


# ---------- Write-time: undo-send-to-review / question-report approve ----------

def test_undo_send_to_review_fills_missing_embedding():
    print("\n# POST /admin/pyq-undo-send-to-review: restores to approved, fills a missing embedding")
    row = pyq_row(review_status="pending", uploaded_by="contractor", uploader_name=server.CONTRACTOR_UPLOADER_NAME, embedding=None)
    client, fake = setup([row])
    server._PYQ_REVIEW_GATE_LAST_SEND = {"ids": [row["id"]], "source_pdf_filename": "x.pdf", "count": 1}
    r = client.post("/admin/pyq-undo-send-to-review", headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    check("count 1", r.json().get("count") == 1, r.text)
    updated = by_id(fake, row["id"])
    check("back to approved", updated["review_status"] == "approved", updated)
    check("embedding filled", updated["embedding"] == [0.1, 0.2, 0.3], updated)


def test_question_report_approve_fills_missing_embedding():
    print("\n# PATCH /admin/question-reports/{id}/approve: reactivates, fills a missing embedding")
    row = pyq_row(review_status="approved", is_active=False, embedding=None)
    client, fake = setup([row])
    r = client.patch(f"/admin/question-reports/{row['id']}/approve", headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    updated = by_id(fake, row["id"])
    check("reactivated", updated["is_active"] is True, updated)
    check("embedding filled", updated["embedding"] == [0.1, 0.2, 0.3], updated)


def test_question_report_approve_pending_row_does_not_embed():
    print("\n# PATCH /admin/question-reports/{id}/approve: a pending row never gets embedded")
    row = pyq_row(review_status="pending", is_active=False, embedding=None)
    client, fake = setup([row])
    r = client.patch(f"/admin/question-reports/{row['id']}/approve", headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    check("embedding still null", by_id(fake, row["id"])["embedding"] is None, by_id(fake, row["id"]))


# ---------- The sweep itself ----------

def test_sweep_fills_only_live_rows_with_null_embedding():
    print("\n# sweep batch: only live (approved+active+en+pyq) rows with a NULL embedding are touched")
    live_missing = pyq_row(review_status="approved", is_active=True, embedding=None)
    live_has_one = pyq_row(review_status="approved", is_active=True, embedding=[0.7, 0.7, 0.7])
    pending_missing = pyq_row(review_status="pending", is_active=True, embedding=None)
    inactive_missing = pyq_row(review_status="approved", is_active=False, embedding=None)
    mock_missing = pyq_row(review_status="approved", is_active=True, embedding=None, source="mock")
    client, fake = setup([live_missing, live_has_one, pending_missing, inactive_missing, mock_missing])
    result = asyncio.run(server._run_pyq_embedding_sweep_batch(50, source="scheduled"))
    check("one candidate found", result.get("candidates") == 1, result)
    check("one filled", result.get("filled") == 1, result)
    check("live+missing row filled", by_id(fake, live_missing["id"])["embedding"] == [0.1, 0.2, 0.3], by_id(fake, live_missing["id"]))
    check("already-embedded row untouched", by_id(fake, live_has_one["id"])["embedding"] == [0.7, 0.7, 0.7], by_id(fake, live_has_one["id"]))
    check("pending row untouched", by_id(fake, pending_missing["id"])["embedding"] is None, by_id(fake, pending_missing["id"]))
    check("inactive row untouched", by_id(fake, inactive_missing["id"])["embedding"] is None, by_id(fake, inactive_missing["id"]))
    check("mock row untouched", by_id(fake, mock_missing["id"])["embedding"] is None, by_id(fake, mock_missing["id"]))


def test_sweep_never_alters_any_other_column():
    print("\n# sweep batch: never writes any column but embedding")
    row = pyq_row(review_status="approved", is_active=True, embedding=None, correct_answer="a", chapter="Laws of Motion")
    client, fake = setup([row])
    asyncio.run(server._run_pyq_embedding_sweep_batch(50, source="scheduled"))
    updated = by_id(fake, row["id"])
    check("correct_answer untouched", updated["correct_answer"] == "a", updated)
    check("chapter untouched", updated["chapter"] == "Laws of Motion", updated)
    check("review_status untouched", updated["review_status"] == "approved", updated)
    check("is_active untouched", updated["is_active"] is True, updated)


def test_sweep_respects_batch_cap():
    print("\n# sweep batch: respects the batch-size cap even when more rows are missing")
    rows = [pyq_row(review_status="approved", is_active=True, embedding=None) for _ in range(5)]
    client, fake = setup(rows)
    result = asyncio.run(server._run_pyq_embedding_sweep_batch(3, source="scheduled"))
    check("candidates capped at 3", result.get("candidates") == 3, result)
    check("filled capped at 3", result.get("filled") == 3, result)
    still_null = sum(1 for r in fake.tables["pyq"] if r["embedding"] is None)
    check("2 rows left for the next run", still_null == 2, fake.tables["pyq"])


def test_sweep_stops_after_consecutive_errors():
    print("\n# sweep batch: stops early after too many CONSECUTIVE failures, doesn't burn the rest")
    rows = [pyq_row(review_status="approved", is_active=True, embedding=None) for _ in range(6)]
    client, fake = setup(rows)
    server.get_embedding = FailNTimes(999)  # every call fails
    result = asyncio.run(server._run_pyq_embedding_sweep_batch(6, source="scheduled"))
    check("stopped early", result.get("stopped_early") is True, result)
    check(f"failed == max consecutive ({server.PYQ_EMBEDDING_SWEEP_MAX_CONSECUTIVE_ERRORS})",
          result.get("failed") == server.PYQ_EMBEDDING_SWEEP_MAX_CONSECUTIVE_ERRORS, result)
    check("filled 0", result.get("filled") == 0, result)
    check("not every row was even attempted", result.get("failed") < 6, result)


def test_sweep_resets_error_streak_on_a_success():
    print("\n# sweep batch: a success in between resets the consecutive-failure streak")
    rows = [pyq_row(review_status="approved", is_active=True, embedding=None) for _ in range(5)]
    client, fake = setup(rows)
    calls = {"n": 0}

    async def flaky(text):
        calls["n"] += 1
        # fails, fails, SUCCEEDS, fails, fails -- never 2 in a row, so the max-consecutive-errors
        # streak (3) should never trip even though there are 4 total failures.
        if calls["n"] in (3,):
            return [0.3, 0.3, 0.3]
        raise RuntimeError("provider blip")

    server.get_embedding = flaky
    result = asyncio.run(server._run_pyq_embedding_sweep_batch(5, source="scheduled"))
    check("did not stop early", result.get("stopped_early") is False, result)
    check("all 5 attempted", result.get("filled") + result.get("failed") == 5, result)
    check("exactly 1 filled", result.get("filled") == 1, result)


# ---------- Locking ----------

def test_sweep_in_process_lock_prevents_concurrent_runs():
    print("\n# sweep batch: the in-process lock stops a manual Fill-now from overlapping a run already in flight")
    row = pyq_row(review_status="approved", is_active=True, embedding=None)
    client, fake = setup([row])

    async def hold_lock_and_run_second_call():
        await server._pyq_embed_sweep_local_lock.acquire()
        try:
            return await server._run_pyq_embedding_sweep_batch(50, source="manual")
        finally:
            server._pyq_embed_sweep_local_lock.release()

    result = asyncio.run(hold_lock_and_run_second_call())
    check("skipped as already_running", result.get("skipped") == "already_running", result)
    check("row never touched", by_id(fake, row["id"])["embedding"] is None, by_id(fake, row["id"]))


def test_sweep_redis_lock_blocks_a_second_worker():
    print("\n# sweep batch: Redis SET NX EX blocks a run while another worker already holds the lock")
    row = pyq_row(review_status="approved", is_active=True, embedding=None)
    fake_redis = FakeRedis()
    client, fake = setup([row], redis=fake_redis)
    fake_redis.store[server._REDIS_PYQ_EMBED_SWEEP_LOCK_KEY] = "some-other-worker-token"
    result = asyncio.run(server._run_pyq_embedding_sweep_batch(50, source="scheduled"))
    check("skipped as locked_by_another_worker", result.get("skipped") == "locked_by_another_worker", result)
    check("row never touched", by_id(fake, row["id"])["embedding"] is None, by_id(fake, row["id"]))


def test_sweep_redis_lock_is_released_after_a_run():
    print("\n# sweep batch: the Redis lock is acquired and released cleanly around a normal run")
    row = pyq_row(review_status="approved", is_active=True, embedding=None)
    fake_redis = FakeRedis()
    client, fake = setup([row], redis=fake_redis)
    result = asyncio.run(server._run_pyq_embedding_sweep_batch(50, source="scheduled"))
    check("ran normally", result.get("filled") == 1, result)
    check("lock released", server._REDIS_PYQ_EMBED_SWEEP_LOCK_KEY not in fake_redis.store, fake_redis.store)


def test_sweep_falls_back_to_in_process_lock_when_redis_unavailable():
    print("\n# sweep batch: with no Redis configured, the in-process lock alone still lets a solo run through")
    row = pyq_row(review_status="approved", is_active=True, embedding=None)
    client, fake = setup([row], redis=None)
    result = asyncio.run(server._run_pyq_embedding_sweep_batch(50, source="scheduled"))
    check("ran normally with no Redis", result.get("filled") == 1, result)


# ---------- Admin endpoints: auth ----------

def test_embeddings_status_rejects_contractor_key_and_no_key():
    print("\n# GET /admin/pyq-embeddings/status: admin-only -- contractor key and no key both 401")
    client, fake = setup([pyq_row(review_status="approved", is_active=True, embedding=None)])
    no_key = client.get("/admin/pyq-embeddings/status")
    check("no key -> 401", no_key.status_code == 401, no_key.status_code)
    server._admin_login_attempts.clear()
    wrong = client.get("/admin/pyq-embeddings/status", headers={"X-Admin-Key": "wrong"})
    check("wrong key -> 401", wrong.status_code == 401, wrong.status_code)
    server._admin_login_attempts.clear()
    contractor = client.get("/admin/pyq-embeddings/status", headers=CONTRACTOR)
    check("contractor key -> 401", contractor.status_code == 401, contractor.status_code)
    server._admin_login_attempts.clear()
    admin = client.get("/admin/pyq-embeddings/status", headers=ADMIN)
    check("admin key -> 200", admin.status_code == 200, admin.status_code)


def test_embeddings_backfill_rejects_contractor_key_and_no_key():
    print("\n# POST /admin/pyq-embeddings/backfill: admin-only -- contractor key and no key both 401")
    client, fake = setup([pyq_row(review_status="approved", is_active=True, embedding=None)])
    no_key = client.post("/admin/pyq-embeddings/backfill")
    check("no key -> 401", no_key.status_code == 401, no_key.status_code)
    server._admin_login_attempts.clear()
    wrong = client.post("/admin/pyq-embeddings/backfill", headers={"X-Admin-Key": "wrong"})
    check("wrong key -> 401", wrong.status_code == 401, wrong.status_code)
    server._admin_login_attempts.clear()
    contractor = client.post("/admin/pyq-embeddings/backfill", headers=CONTRACTOR)
    check("contractor key -> 401", contractor.status_code == 401, contractor.status_code)
    server._admin_login_attempts.clear()
    admin = client.post("/admin/pyq-embeddings/backfill", headers=ADMIN)
    check("admin key -> 200", admin.status_code == 200, admin.status_code)
    check("filled 1", admin.json().get("filled") == 1, admin.text)


def test_embeddings_status_reports_counts_by_subject():
    print("\n# GET /admin/pyq-embeddings/status: counts total live + missing, split by subject")
    rows = [
        pyq_row(subject="Physics", review_status="approved", is_active=True, embedding=None),
        pyq_row(subject="Physics", review_status="approved", is_active=True, embedding=None),
        pyq_row(subject="Chemistry", review_status="approved", is_active=True, embedding=None),
        pyq_row(subject="Biology", review_status="approved", is_active=True, embedding=[0.1, 0.1, 0.1]),
    ]
    client, fake = setup(rows)
    r = client.get("/admin/pyq-embeddings/status", headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    data = r.json()
    check("live_total 4", data.get("live_total") == 4, data)
    check("missing_total 3", data.get("missing_total") == 3, data)
    check("Physics missing 2", data.get("missing_by_subject", {}).get("Physics") == 2, data)
    check("Chemistry missing 1", data.get("missing_by_subject", {}).get("Chemistry") == 1, data)
    check("Biology missing 0", data.get("missing_by_subject", {}).get("Biology") == 0, data)


def test_embeddings_backfill_limit_is_capped():
    print("\n# POST /admin/pyq-embeddings/backfill?limit=...: clamped to PYQ_EMBEDDING_BACKFILL_MAX_LIMIT")
    rows = [pyq_row(review_status="approved", is_active=True, embedding=None) for _ in range(3)]
    client, fake = setup(rows)
    r = client.post(f"/admin/pyq-embeddings/backfill?limit={server.PYQ_EMBEDDING_BACKFILL_MAX_LIMIT + 500}", headers=ADMIN)
    check("200 OK", r.status_code == 200, r.text)
    check("filled only the 3 that existed (limit clamp didn't error out)", r.json().get("filled") == 3, r.text)


def main():
    tests = [
        test_pyq_review_approve_fills_missing_embedding,
        test_pyq_review_approve_leaves_existing_embedding_alone,
        test_pyq_review_needs_fix_never_touches_embedding,
        test_pyq_review_approve_provider_failure_still_succeeds,
        test_pyq_update_text_edit_always_regenerates_embedding,
        test_pyq_update_chapter_edit_regenerates_embedding,
        test_pyq_update_reactivate_ensures_missing_embedding,
        test_pyq_update_reactivate_pending_row_does_not_embed,
        test_pyq_update_other_field_edit_does_not_touch_embedding,
        test_pyq_bulk_update_chapter_refreshes_every_row,
        test_pyq_bulk_update_is_active_true_ensures_missing_only_for_approved,
        test_pyq_bulk_update_chapter_and_deactivate_combined,
        test_pyq_bulk_update_deactivate_never_touches_embedding,
        test_auto_check_fills_embedding_when_it_auto_approves,
        test_auto_check_recheck_mode_never_embeds,
        test_auto_approve_all_fills_missing_embeddings,
        test_undo_send_to_review_fills_missing_embedding,
        test_question_report_approve_fills_missing_embedding,
        test_question_report_approve_pending_row_does_not_embed,
        test_sweep_fills_only_live_rows_with_null_embedding,
        test_sweep_never_alters_any_other_column,
        test_sweep_respects_batch_cap,
        test_sweep_stops_after_consecutive_errors,
        test_sweep_resets_error_streak_on_a_success,
        test_sweep_in_process_lock_prevents_concurrent_runs,
        test_sweep_redis_lock_blocks_a_second_worker,
        test_sweep_redis_lock_is_released_after_a_run,
        test_sweep_falls_back_to_in_process_lock_when_redis_unavailable,
        test_embeddings_status_rejects_contractor_key_and_no_key,
        test_embeddings_backfill_rejects_contractor_key_and_no_key,
        test_embeddings_status_reports_counts_by_subject,
        test_embeddings_backfill_limit_is_capped,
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
