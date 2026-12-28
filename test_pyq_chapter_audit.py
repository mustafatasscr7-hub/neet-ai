"""Regression tests for the Chapter audit endpoints (PART B of "fix wrong/missing PYQ
chapters"): /admin/pyq-chapter-audit/multi-chapter-pdfs, pdf-breakdown, no-chapter,
no-source-pdf, bulk-set, last-bulk, undo. See server.py's own "Admin: Chapter audit" section.

Same offline fake-Supabase approach as test_pyq_send_to_review.py: server.async_client is an
httpx client backed by an in-memory PostgREST stand-in -- never a real database. This fake adds
`not.is.null` and composite `or=(a,b)` support on top of that file's is/eq/neq/in, since the
Chapter audit endpoints use both (source_pdf_filename=not.is.null, and the "(chapter.is.null,
chapter.eq.)" / "(source_pdf_filename.is.null,source_pdf_filename.eq.)" empty-chapter filters).

Run with: python test_pyq_chapter_audit.py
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


class FakeSupabase:
    """PostgREST stand-in for the Chapter audit endpoints: eq./neq./in./is.null/not.is.null
    single-field filters (AND'd across every param, same as real PostgREST), plus a composite
    `or=(field.op.arg,field.op.arg)` filter (OR'd), count=exact, return=representation."""

    def __init__(self):
        self.tables = {"pyq": []}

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

    @classmethod
    def matches_or(cls, row, or_expr):
        inner = or_expr.strip()
        if inner.startswith("(") and inner.endswith(")"):
            inner = inner[1:-1]
        for part in inner.split(","):
            field, _, cond = part.partition(".")
            cond_rest = part[len(field) + 1:]
            if cls.matches_one(row, field, cond_rest):
                return True
        return False

    def filtered(self, table, params):
        rows = self.tables.get(table, [])
        for field, cond in params:
            if field in ("select", "order", "limit", "offset"):
                continue
            if field == "or":
                rows = [r for r in rows if self.matches_or(r, cond)]
            else:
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
        raise AssertionError(f"fake PostgREST: unsupported {method}")


def pyq_row(*, subject="Physics", chapter="Semiconductor Electronics", class_=12,
            filename="28 Semiconductor Electronics.pdf", review_status="approved", **extra):
    row = {
        "id": str(uuid.uuid4()), "subject": subject, "chapter": chapter, "class": class_,
        "year": 2020, "question": f"Q {uuid.uuid4().hex[:8]}?", "option_a": "a", "option_b": "b",
        "option_c": "c", "option_d": "d", "correct_answer": "a", "is_active": True,
        "review_status": review_status, "uploaded_by": "admin", "uploader_name": None,
        "source_pdf_filename": filename, "source": "pyq", "language": "en",
    }
    row.update(extra)
    return row


async def fake_embedding(text):
    return [0.1, 0.2, 0.3]


def setup(rows=()):
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._PYQ_CHAPTER_AUDIT_LAST_BULK = None
    server._admin_login_attempts.clear()
    server._rate_buckets.clear()
    server._rate_windows.clear()
    server.get_embedding = fake_embedding
    fake = FakeSupabase()
    fake.tables["pyq"] = list(rows)
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    client = TestClient(server.app)  # no `with`: skips startup hooks, nothing here needs them
    return client, fake


def test_multi_chapter_pdfs_only_lists_pdfs_with_more_than_one_real_chapter():
    print("\n# multi-chapter-pdfs: only PDFs spread across >1 real chapter, with correct top_chapter/share")
    scattered = [
        pyq_row(filename="28 Semiconductor Electronics.pdf", chapter="Semiconductor Electronics"),
        pyq_row(filename="28 Semiconductor Electronics.pdf", chapter="Semiconductor Electronics"),
        pyq_row(filename="28 Semiconductor Electronics.pdf", chapter="Semiconductor Electronics"),
        pyq_row(filename="28 Semiconductor Electronics.pdf", chapter="Moving Charges and Magnetism"),
        pyq_row(filename="28 Semiconductor Electronics.pdf", chapter=None),  # no-chapter row, counts toward total, not toward chapters_count
    ]
    clean = [
        pyq_row(filename="04 Laws of Motion.pdf", chapter="Laws of Motion"),
        pyq_row(filename="04 Laws of Motion.pdf", chapter="Laws of Motion"),
    ]
    one_chapter_plus_blanks = [
        pyq_row(filename="03 Motion in a Plane.pdf", chapter="Motion in a Plane"),
        pyq_row(filename="03 Motion in a Plane.pdf", chapter=None),
    ]
    client, fake = setup(scattered + clean + one_chapter_plus_blanks)
    r = client.get("/admin/pyq-chapter-audit/multi-chapter-pdfs", headers=ADMIN).json()
    pdfs = {p["source_pdf_filename"]: p for p in r.get("pdfs", [])}
    check("the scattered PDF is listed", "28 Semiconductor Electronics.pdf" in pdfs, r)
    check("a single-chapter PDF (Laws of Motion) is NOT listed", "04 Laws of Motion.pdf" not in pdfs, r)
    check("a PDF with one real chapter plus blanks is NOT listed (not a multi-chapter spread)",
          "03 Motion in a Plane.pdf" not in pdfs, r)
    entry = pdfs.get("28 Semiconductor Electronics.pdf", {})
    check("total includes the no-chapter row (5)", entry.get("total") == 5, entry)
    check("chapters_count excludes the no-chapter bucket (2 real chapters)", entry.get("chapters_count") == 2, entry)
    check("top_chapter is the majority one", entry.get("top_chapter") == "Semiconductor Electronics", entry)
    check("top_chapter_count is 3", entry.get("top_chapter_count") == 3, entry)
    check("top_chapter_share is 3/5 = 0.6", entry.get("top_chapter_share") == 0.6, entry)


def test_multi_chapter_pdfs_subject_filter():
    print("\n# multi-chapter-pdfs: subject filter narrows correctly")
    phys = [
        pyq_row(subject="Physics", filename="28 Semiconductor Electronics.pdf", chapter="Semiconductor Electronics"),
        pyq_row(subject="Physics", filename="28 Semiconductor Electronics.pdf", chapter="Moving Charges and Magnetism"),
    ]
    chem = [
        pyq_row(subject="Chemistry", filename="AMINES.pdf", chapter="Amines"),
        pyq_row(subject="Chemistry", filename="AMINES.pdf", chapter="Hydrocarbons"),
    ]
    client, fake = setup(phys + chem)
    r_phys = client.get("/admin/pyq-chapter-audit/multi-chapter-pdfs", params={"subject": "Physics"}, headers=ADMIN).json()
    names = {p["source_pdf_filename"] for p in r_phys.get("pdfs", [])}
    check("Physics filter only returns the Physics PDF", names == {"28 Semiconductor Electronics.pdf"}, r_phys)
    r_bad = client.get("/admin/pyq-chapter-audit/multi-chapter-pdfs", params={"subject": "Nope"}, headers=ADMIN).json()
    check("an invalid subject is rejected", "error" in r_bad, r_bad)


def test_pdf_breakdown_counts_including_null_chapter_bucket():
    print("\n# pdf-breakdown: per-chapter counts, including a null-chapter bucket")
    rows = [
        pyq_row(filename="X.pdf", chapter="Amines"),
        pyq_row(filename="X.pdf", chapter="Amines"),
        pyq_row(filename="X.pdf", chapter="Hydrocarbons"),
        pyq_row(filename="X.pdf", chapter=None),
    ]
    client, fake = setup(rows)
    r = client.get("/admin/pyq-chapter-audit/pdf-breakdown", params={"source_pdf_filename": "X.pdf"}, headers=ADMIN).json()
    check("total is 4", r.get("total") == 4, r)
    by_chapter = {b["chapter"]: b["count"] for b in r.get("breakdown", [])}
    check("Amines count is 2", by_chapter.get("Amines") == 2, r)
    check("Hydrocarbons count is 1", by_chapter.get("Hydrocarbons") == 1, r)
    check("the null-chapter bucket is present with count 1", by_chapter.get(None) == 1, r)

    r_empty = client.get("/admin/pyq-chapter-audit/pdf-breakdown", params={"source_pdf_filename": ""}, headers=ADMIN).json()
    check("an empty filename is rejected", "error" in r_empty, r_empty)


def test_no_chapter_filters_and_pagination():
    print("\n# no-chapter: subject/review_status/source_pdf_filename filters and pagination")
    rows = (
        [pyq_row(subject="Biology", chapter=None, review_status="pending", filename="A.pdf") for _ in range(3)]
        + [pyq_row(subject="Biology", chapter=None, review_status="approved", filename="B.pdf")]
        + [pyq_row(subject="Physics", chapter=None, review_status="pending", filename="A.pdf")]
        + [pyq_row(subject="Biology", chapter="Amines", review_status="pending", filename="A.pdf")]  # has a chapter -- never listed
    )
    client, fake = setup(rows)
    r_all = client.get("/admin/pyq-chapter-audit/no-chapter", headers=ADMIN).json()
    check("total excludes the row that already has a chapter", r_all.get("total") == 5, r_all)

    r_bio = client.get("/admin/pyq-chapter-audit/no-chapter", params={"subject": "Biology"}, headers=ADMIN).json()
    check("subject filter narrows to Biology's 4 chapter-less rows", r_bio.get("total") == 4, r_bio)

    r_status = client.get("/admin/pyq-chapter-audit/no-chapter", params={"subject": "Biology", "review_status": "pending"}, headers=ADMIN).json()
    check("review_status filter narrows to 3", r_status.get("total") == 3, r_status)

    r_file = client.get("/admin/pyq-chapter-audit/no-chapter", params={"source_pdf_filename": "B.pdf"}, headers=ADMIN).json()
    check("source_pdf_filename filter narrows to 1", r_file.get("total") == 1, r_file)

    r_page1 = client.get("/admin/pyq-chapter-audit/no-chapter", params={"limit": 2, "offset": 0}, headers=ADMIN).json()
    r_page2 = client.get("/admin/pyq-chapter-audit/no-chapter", params={"limit": 2, "offset": 2}, headers=ADMIN).json()
    check("page 1 returns 2 rows", len(r_page1.get("rows", [])) == 2, r_page1)
    check("page 2 returns 2 more rows", len(r_page2.get("rows", [])) == 2, r_page2)
    page1_ids = {row["id"] for row in r_page1["rows"]}
    page2_ids = {row["id"] for row in r_page2["rows"]}
    check("the two pages don't overlap", page1_ids.isdisjoint(page2_ids), (page1_ids, page2_ids))

    r_bad_status = client.get("/admin/pyq-chapter-audit/no-chapter", params={"review_status": "bogus"}, headers=ADMIN).json()
    check("an invalid review_status is rejected", "error" in r_bad_status, r_bad_status)


def test_no_source_pdf_listing():
    print("\n# no-source-pdf: lists rows with no source_pdf_filename, for manual handling")
    rows = [
        pyq_row(filename=None, subject="Chemistry"),
        pyq_row(filename="", subject="Chemistry"),
        pyq_row(filename="X.pdf", subject="Chemistry"),  # has a filename -- never listed here
    ]
    client, fake = setup(rows)
    r = client.get("/admin/pyq-chapter-audit/no-source-pdf", headers=ADMIN).json()
    check("both filename-less rows (null and empty string) are listed, the real-filename row is not", r.get("total") == 2, r)


def test_bulk_set_by_filename_updates_chapter_and_class_and_refreshes_embeddings():
    print("\n# bulk-set (source_pdf_filename mode): updates chapter+class, refreshes embeddings, never touches review_status")
    rows = [
        pyq_row(subject="Physics", filename="28 Semiconductor Electronics.pdf", chapter="Moving Charges and Magnetism", class_=12, review_status="pending"),
        pyq_row(subject="Physics", filename="28 Semiconductor Electronics.pdf", chapter=None, class_=None, review_status="approved"),
        pyq_row(subject="Physics", filename="04 Laws of Motion.pdf", chapter="Laws of Motion"),  # different PDF -- untouched
    ]
    client, fake = setup(rows)
    before_embeddings = {r["id"]: r.get("embedding") for r in fake.tables["pyq"]}
    r = client.post("/admin/pyq-chapter-audit/bulk-set", json={
        "subject": "Physics", "chapter": "Semiconductor Electronics: Materials, Devices and Simple Circuits",
        "source_pdf_filename": "28 Semiconductor Electronics.pdf",
    }, headers=ADMIN).json()
    check("reports 2 updated", r.get("count") == 2, r)
    check("reports 2 embeddings refreshed", r.get("embeddings_refreshed") == 2, r)
    check("class comes back 12 (Physics class-12 chapter)", r.get("class") == 12, r)

    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    for row in rows[:2]:
        updated = by_id[row["id"]]
        check(f"row {row['id'][:8]} chapter updated", updated["chapter"] == "Semiconductor Electronics: Materials, Devices and Simple Circuits", updated)
        check(f"row {row['id'][:8]} class updated to 12", updated["class"] == 12, updated)
        check(f"row {row['id'][:8]} review_status untouched", updated["review_status"] == row["review_status"], updated)
        check(f"row {row['id'][:8]} embedding refreshed (changed from before)", updated.get("embedding") != before_embeddings[row["id"]], updated)
    other = by_id[rows[2]["id"]]
    check("the other PDF's row is completely untouched", other["chapter"] == "Laws of Motion", other)


def test_bulk_set_by_ids():
    print("\n# bulk-set (ids mode): updates only the given ids")
    a = pyq_row(subject="Chemistry", chapter=None, class_=None)
    b = pyq_row(subject="Chemistry", chapter=None, class_=None)
    other = pyq_row(subject="Chemistry", chapter="Hydrocarbons")
    client, fake = setup([a, b, other])
    r = client.post("/admin/pyq-chapter-audit/bulk-set", json={
        "subject": "Chemistry", "chapter": "Amines", "ids": [a["id"], b["id"]],
    }, headers=ADMIN).json()
    check("reports 2 updated", r.get("count") == 2, r)
    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    check("a updated", by_id[a["id"]]["chapter"] == "Amines", by_id[a["id"]])
    check("b updated", by_id[b["id"]]["chapter"] == "Amines", by_id[b["id"]])
    check("the untargeted row is untouched", by_id[other["id"]]["chapter"] == "Hydrocarbons", by_id[other["id"]])


def test_bulk_set_rejects_both_or_neither_of_filename_and_ids():
    print("\n# bulk-set: exactly one of source_pdf_filename/ids is required")
    client, fake = setup([pyq_row()])
    r_neither = client.post("/admin/pyq-chapter-audit/bulk-set", json={"subject": "Physics", "chapter": "Laws of Motion"}, headers=ADMIN).json()
    check("neither given -> error", "error" in r_neither, r_neither)
    r_both = client.post("/admin/pyq-chapter-audit/bulk-set", json={
        "subject": "Physics", "chapter": "Laws of Motion", "source_pdf_filename": "x.pdf", "ids": ["a"],
    }, headers=ADMIN).json()
    check("both given -> error", "error" in r_both, r_both)
    r_no_chapter = client.post("/admin/pyq-chapter-audit/bulk-set", json={"subject": "Physics", "chapter": "", "ids": ["a"]}, headers=ADMIN).json()
    check("empty chapter -> error", "error" in r_no_chapter, r_no_chapter)
    r_bad_subject = client.post("/admin/pyq-chapter-audit/bulk-set", json={"subject": "Nope", "chapter": "x", "ids": ["a"]}, headers=ADMIN).json()
    check("invalid subject -> error", "error" in r_bad_subject, r_bad_subject)


def test_bulk_set_ambiguous_chapter_leaves_existing_class_untouched():
    print("\n# bulk-set: an ambiguous chapter (in both class 11 and 12) never nulls out an existing class value")
    # "The p-Block Elements" is in both Chemistry 11 and 12 in PYQ_CHAPTER_SYLLABUS.
    row_with_class = pyq_row(subject="Chemistry", chapter="Hydrocarbons", class_=11)
    row_without_class = pyq_row(subject="Chemistry", chapter=None, class_=None)
    client, fake = setup([row_with_class, row_without_class])
    r = client.post("/admin/pyq-chapter-audit/bulk-set", json={
        "subject": "Chemistry", "chapter": "The p-Block Elements",
        "ids": [row_with_class["id"], row_without_class["id"]],
    }, headers=ADMIN).json()
    check("class comes back null (ambiguous chapter)", r.get("class") is None, r)
    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    check("the row that already had class=11 keeps it (not nulled out)", by_id[row_with_class["id"]]["class"] == 11, by_id[row_with_class["id"]])
    check("the row with no class stays null", by_id[row_without_class["id"]]["class"] is None, by_id[row_without_class["id"]])
    check("both rows got the new chapter", all(by_id[i]["chapter"] == "The p-Block Elements" for i in (row_with_class["id"], row_without_class["id"])), by_id)


def test_undo_reverts_different_prior_values_per_row():
    print("\n# undo: reverts each row to its OWN prior chapter/class (not a uniform revert)")
    a = pyq_row(subject="Physics", filename="F.pdf", chapter="Moving Charges and Magnetism", class_=12)
    b = pyq_row(subject="Physics", filename="F.pdf", chapter=None, class_=None)
    client, fake = setup([a, b])
    client.post("/admin/pyq-chapter-audit/bulk-set", json={
        "subject": "Physics", "chapter": "Semiconductor Electronics: Materials, Devices and Simple Circuits",
        "source_pdf_filename": "F.pdf",
    }, headers=ADMIN).json()

    last = client.get("/admin/pyq-chapter-audit/last-bulk", headers=ADMIN).json()
    check("undo is available right after a bulk-set", last.get("available") is True and last.get("count") == 2, last)

    undo = client.post("/admin/pyq-chapter-audit/undo", headers=ADMIN).json()
    check("undo reverts 2 rows", undo.get("count") == 2, undo)
    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    check("row a is back to its OWN prior chapter", by_id[a["id"]]["chapter"] == "Moving Charges and Magnetism", by_id[a["id"]])
    check("row a is back to its OWN prior class", by_id[a["id"]]["class"] == 12, by_id[a["id"]])
    check("row b is back to no chapter", by_id[b["id"]]["chapter"] is None, by_id[b["id"]])
    check("row b is back to no class", by_id[b["id"]]["class"] is None, by_id[b["id"]])

    last_after = client.get("/admin/pyq-chapter-audit/last-bulk", headers=ADMIN).json()
    check("undo slot is cleared after use", last_after.get("available") is False, last_after)

    second_undo = client.post("/admin/pyq-chapter-audit/undo", headers=ADMIN).json()
    check("undoing again with nothing left returns a clean error", second_undo.get("error") == "Nothing to undo", second_undo)


def test_undo_skips_a_row_a_human_already_retagged():
    print("\n# undo: skips a row a human already re-tagged since the bulk-set (safety filter)")
    a = pyq_row(subject="Physics", filename="F.pdf", chapter="Moving Charges and Magnetism", class_=12)
    b = pyq_row(subject="Physics", filename="F.pdf", chapter=None, class_=None)
    client, fake = setup([a, b])
    client.post("/admin/pyq-chapter-audit/bulk-set", json={
        "subject": "Physics", "chapter": "Semiconductor Electronics: Materials, Devices and Simple Circuits",
        "source_pdf_filename": "F.pdf",
    }, headers=ADMIN).json()

    # A human re-tags row a to something else in the meantime.
    by_id = {row["id"]: row for row in fake.tables["pyq"]}
    by_id[a["id"]]["chapter"] = "Atoms"

    undo = client.post("/admin/pyq-chapter-audit/undo", headers=ADMIN).json()
    check("undo reports only row b (row a no longer matched the bulk-set's chapter)", undo.get("count") == 1, undo)
    check("row a's human re-tag is left completely alone", by_id[a["id"]]["chapter"] == "Atoms", by_id[a["id"]])
    check("row b is reverted", by_id[b["id"]]["chapter"] is None, by_id[b["id"]])


def test_contractor_key_rejected_on_every_endpoint():
    print("\n# CONTRACTOR_PDF_KEY never works on any Chapter audit endpoint")
    row = pyq_row(filename="28 Semiconductor Electronics.pdf", chapter="Moving Charges and Magnetism")
    client, fake = setup([row])
    endpoints = [
        ("GET", "/admin/pyq-chapter-audit/multi-chapter-pdfs", None),
        ("GET", "/admin/pyq-chapter-audit/pdf-breakdown?source_pdf_filename=x.pdf", None),
        ("GET", "/admin/pyq-chapter-audit/no-chapter", None),
        ("GET", "/admin/pyq-chapter-audit/no-source-pdf", None),
        ("POST", "/admin/pyq-chapter-audit/bulk-set", {"subject": "Physics", "chapter": "Laws of Motion", "ids": [row["id"]]}),
        ("GET", "/admin/pyq-chapter-audit/last-bulk", None),
        ("POST", "/admin/pyq-chapter-audit/undo", None),
    ]
    for method, url, body in endpoints:
        server._admin_login_attempts.clear()
        resp = client.get(url, headers=CONTRACTOR) if method == "GET" else client.post(url, json=body, headers=CONTRACTOR)
        check(f"contractor key rejected on {method} {url} -> 401", resp.status_code == 401, resp.status_code)

    server._admin_login_attempts.clear()
    no_key = client.get("/admin/pyq-chapter-audit/multi-chapter-pdfs", headers={})
    check("no key at all -> 401", no_key.status_code == 401, no_key.status_code)
    server._admin_login_attempts.clear()
    check("no row was actually touched by any rejected attempt", fake.tables["pyq"][0]["chapter"] == "Moving Charges and Magnetism", fake.tables["pyq"][0])


def main():
    tests = [
        test_multi_chapter_pdfs_only_lists_pdfs_with_more_than_one_real_chapter,
        test_multi_chapter_pdfs_subject_filter,
        test_pdf_breakdown_counts_including_null_chapter_bucket,
        test_no_chapter_filters_and_pagination,
        test_no_source_pdf_listing,
        test_bulk_set_by_filename_updates_chapter_and_class_and_refreshes_embeddings,
        test_bulk_set_by_ids,
        test_bulk_set_rejects_both_or_neither_of_filename_and_ids,
        test_bulk_set_ambiguous_chapter_leaves_existing_class_untouched,
        test_undo_reverts_different_prior_values_per_row,
        test_undo_skips_a_row_a_human_already_retagged,
        test_contractor_key_rejected_on_every_endpoint,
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
