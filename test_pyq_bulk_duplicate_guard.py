"""Regression test for the duplicate-content guard on /admin/pyq-bulk-create (server.py's
admin_pyq_bulk_create, via _pyq_bulk_create_duplicate_indexes/_find_mock_duplicate/
_find_pyq_paper_duplicate) -- the bulk/resubmit path admin-pdf-review.html's "Save All Reviewed",
contractor-pdf-review.html's own twin, and admin-scanned-paste-parser.html's bulk save all call.

Run with: python test_pyq_bulk_duplicate_guard.py
Same offline fake-Supabase approach as test_contractor_mock_queue.py / test_pyq_upload_log.py:
server.async_client is swapped for an httpx client backed by an in-memory PostgREST stand-in, and
the endpoint coroutine is awaited directly.

Mock Test-2 (2026-12-21) had 134 real duplicate rows from a re-scan landing on top of already-
approved rows, through this exact endpoint, with no content check at all -- this is the backstop
for that endpoint, mirroring the single "Add question above/below" endpoint's own
_find_mock_duplicate check (already fixed separately) but for a whole batch at once.

Covers:
  * a fresh mock/paper (no existing rows) inserts every question unchanged -- 0 skipped;
  * a full re-scan (every new row text-identical to an already-approved one) adds 0 rows;
  * a partial overlap adds only the genuinely new rows, skipping the duplicates;
  * a LaTeX-wrapper variant (\\mathrm{} vs \\text{}, \\left/\\right) is still recognized as the
    same question -- the real shape of Mock Test-2's actual duplicates;
  * allow_duplicate=True bypasses the check entirely;
  * a restore item (id set) is never treated as a duplicate, even if its text matches;
  * the same text in a different mock, or a different subject, is never a false-positive match;
  * a plain PYQ paper insert is scoped by source_tag+year+subject, not shared with every PYQ ever
    uploaded in that subject.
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
        self.tables = {"pyq": [], "pyq_upload_log": [], "pyq_delete_log": []}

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
            if field == "or":
                parts = cond.strip("()").split(",")

                def any_match(r):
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
        params = list(request.url.params.multi_items())
        p = dict(params)
        if method == "GET":
            rows = self.filtered(table, params)
            offset = int(p.get("offset") or 0)
            rows = rows[offset:]
            if p.get("limit"):
                rows = rows[: int(p["limit"])]
            sel = p.get("select", "*")
            if sel != "*":
                cols = sel.split(",")
                rows = [{c: r.get(c) for c in cols} for r in rows]
            return httpx.Response(200, json=copy.deepcopy(rows))
        body = json.loads(request.content or b"null")
        rep = "return=representation" in request.headers.get("prefer", "")
        if method == "POST":
            out = []
            for item in (body if isinstance(body, list) else [body]):
                row = dict(item)
                row.setdefault("id", str(uuid.uuid4()))
                row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                if table == "pyq":
                    row.setdefault("source", "pyq")
                self.tables.setdefault(table, []).append(row)
                out.append(row)
            return httpx.Response(201, json=copy.deepcopy(out) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


def pyq_row(status="approved", *, source="pyq", mock_name=None, mock_position=None,
            question="Q", source_tag=None, year=None, **extra):
    now = datetime.now(timezone.utc).isoformat()
    row = {
        "id": str(uuid.uuid4()), "subject": "Physics", "chapter": "1", "class": 12, "year": year,
        "question": question, "option_a": "a", "option_b": "b", "option_c": "c", "option_d": "d",
        "correct_answer": "a", "has_diagram": False, "diagram_url": None, "is_active": True,
        "review_status": status, "uploaded_by": "contractor", "uploaded_at": now,
        "created_at": now, "source": source, "mock_name": mock_name, "mock_position": mock_position,
        "source_tag": source_tag, "source_pdf_filename": None,
    }
    row.update(extra)
    return row


def question(text, **extra):
    base = {"subject": "Physics", "chapter": "1", "question": text,
            "option_a": "a", "option_b": "b", "option_c": "c", "option_d": "d"}
    base.update(extra)
    return server.PyqQuestionCreate(**base)


async def _noop_embed(*args, **kwargs):
    pass


async def main():
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server._embed_pyq_row_background = _noop_embed
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY

    async def create(role, questions, **over):
        body = server.PyqBulkCreate(questions=questions, **over)
        r = await server.admin_pyq_bulk_create(body, role)
        await asyncio.sleep(0)
        return r

    # ---- fresh mock, no existing rows: every question inserted unchanged, 0 skipped ----
    fake.tables["pyq"] = []
    qs = [question(f"Fresh Q{i}?", source="mock", mock_name="Mock Test 9", mock_position=i) for i in range(1, 4)]
    r = await create("admin", qs)
    check("fresh bulk insert: all 3 created", len(r.get("created", [])) == 3, r)
    check("fresh bulk insert: 0 skipped", r.get("skipped_duplicates") == 0, r)
    check("fresh bulk insert: duplicate_item_indexes is empty", r.get("duplicate_item_indexes") == [], r)

    # ---- full re-scan: every new row text-identical to an already-approved one -> adds 0 rows.
    # Deliberately resubmitted at DIFFERENT positions (4,5,6 vs the originals' 1,2,3) -- a real
    # re-scan can land on scrambled positions (Mock Test-2's own legacy data), so the check must
    # match on subject+text alone, never on mock_position lining up. ----
    fake.tables["pyq"] = [
        pyq_row("approved", source="mock", mock_name="Mock Test 2", mock_position=p, question=f"Q{p}?")
        for p in (1, 2, 3)
    ]
    rescanned = [question(f"Q{p}?", source="mock", mock_name="Mock Test 2", mock_position=p + 3) for p in (1, 2, 3)]
    r = await create("admin", rescanned)
    check("full re-scan: 0 rows created", r.get("created") == [], r)
    check("full re-scan: skipped_duplicates == 3", r.get("skipped_duplicates") == 3, r)
    check("full re-scan: duplicate_item_indexes covers all 3 positions", r.get("duplicate_item_indexes") == [0, 1, 2], r)
    check("full re-scan: no new row actually landed in the table",
          len([x for x in fake.tables["pyq"] if x.get("mock_name") == "Mock Test 2"]) == 3, fake.tables["pyq"])

    # ---- partial overlap: only the genuinely new rows get added ----
    fake.tables["pyq"] = [
        pyq_row("approved", source="mock", mock_name="Mock Test 3", mock_position=1, question="Overlap Q1?"),
        pyq_row("pending", source="mock", mock_name="Mock Test 3", mock_position=2, question="Overlap Q2?"),
    ]
    mixed = [
        question("Overlap Q1?", source="mock", mock_name="Mock Test 3", mock_position=1),  # dup of approved
        question("Overlap Q2?", source="mock", mock_name="Mock Test 3", mock_position=2),  # dup of pending
        question("Brand New Q3?", source="mock", mock_name="Mock Test 3", mock_position=3),  # genuinely new
    ]
    r = await create("admin", mixed)
    check("partial overlap: only 1 row created", len(r.get("created", [])) == 1, r)
    check("partial overlap: the created row is the new one", r["created"][0]["question"] == "Brand New Q3?", r)
    check("partial overlap: skipped_duplicates == 2", r.get("skipped_duplicates") == 2, r)
    check("partial overlap: duplicate_item_indexes == [0, 1]", r.get("duplicate_item_indexes") == [0, 1], r)

    # ---- LaTeX-wrapper variant: \mathrm{}/\left\right vs \text{} still recognized as a duplicate ----
    fake.tables["pyq"] = [pyq_row(
        "approved", source="mock", mock_name="Mock Test 4", mock_position=1,
        question=r"$$\text{A small fish } 0.4\text{ m below the surface, seen at } \left(\mu=\frac{4}{3}\right)\text{:}$$",
    )]
    r = await create("admin", [question(
        r"$$\mathrm{A\ small\ fish\ } 0.4\ \mathrm{m\ below\ the\ surface,\ seen\ at\ } \left(\mu=\frac{4}{3}\right)\mathrm{:}$$",
        source="mock", mock_name="Mock Test 4", mock_position=2,
    )])
    check("LaTeX-wrapper variant (mathrm vs text, left/right) recognized as the same question",
          r.get("created") == [] and r.get("skipped_duplicates") == 1, r)

    # ---- allow_duplicate=True bypasses the check entirely ----
    fake.tables["pyq"] = [pyq_row("approved", source="mock", mock_name="Mock Test 5", mock_position=1, question="Dup Q?")]
    r = await create("admin", [question("Dup Q?", source="mock", mock_name="Mock Test 5", mock_position=2)], allow_duplicate=True)
    check("allow_duplicate=True inserts the duplicate anyway", len(r.get("created", [])) == 1, r)
    check("allow_duplicate=True: skipped_duplicates == 0", r.get("skipped_duplicates") == 0, r)

    # ---- a restore item (id set) is never treated as a duplicate, even with matching text ----
    existing_row = pyq_row("rejected", source="mock", mock_name="Mock Test 6", mock_position=1, question="Restore Q?")
    fake.tables["pyq"] = [existing_row]
    restore_q = question("Restore Q?", source="mock", mock_name="Mock Test 6", mock_position=1, id=existing_row["id"])
    r = await create("admin", [restore_q])
    check("a restore item (id set) is never skipped as a duplicate", len(r.get("created", [])) == 1, r)

    # ---- same text in a DIFFERENT mock is not a duplicate ----
    fake.tables["pyq"] = [pyq_row("approved", source="mock", mock_name="Mock Test 7", mock_position=1, question="Shared text?")]
    r = await create("admin", [question("Shared text?", source="mock", mock_name="Mock Test 8", mock_position=1)])
    check("same text in a different mock is not flagged", len(r.get("created", [])) == 1, r)

    # ---- same text in a DIFFERENT subject (same mock) is not a duplicate ----
    fake.tables["pyq"] = [pyq_row("approved", source="mock", mock_name="Mock Test 7", mock_position=1, subject="Physics", question="Subject text?")]
    r = await create("admin", [question("Subject text?", source="mock", mock_name="Mock Test 7", mock_position=50, subject="Chemistry")])
    check("same text in a different subject (same mock) is not flagged", len(r.get("created", [])) == 1, r)

    # ---- plain PYQ paper insert: scoped by source_tag+year+subject, not shared across every PYQ ----
    fake.tables["pyq"] = [pyq_row("approved", source="pyq", source_tag="NEET 2023", year=2023, question="Paper Q1?")]
    r = await create("admin", [question("Paper Q1?", source_tag="NEET 2023", year=2023)])
    check("PYQ duplicate within the same paper (source_tag+year+subject) is skipped",
          r.get("created") == [] and r.get("skipped_duplicates") == 1, r)
    # Same text, but no existing row yet under this OTHER paper (source_tag/year differ) -- not a duplicate.
    r = await create("admin", [question("Paper Q1?", source_tag="NEET 2022", year=2022)])
    check("the SAME text is NOT flagged against a different paper (source_tag/year)", len(r.get("created", [])) == 1, r)

    # ---- a plain PYQ with no year/source_tag is never checked (not enough scope to match safely) ----
    fake.tables["pyq"] = [pyq_row("approved", source="pyq", question="No paper info Q?")]
    r = await create("admin", [question("No paper info Q?")])
    check("a PYQ item with no year/source_tag is inserted unchecked", len(r.get("created", [])) == 1, r)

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
