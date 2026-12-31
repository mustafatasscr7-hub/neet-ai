"""Regression tests for /admin/pyq-chapter-audit/questions -- the endpoint behind the Chapter
audit Review drawer in admin-pyq-preview.html (opens the actual questions behind a Multi-chapter
PDFs row, one of its chapter breakdown lines, or the current No-chapter list).

Same offline fake-Supabase approach as test_pyq_chapter_audit.py, extended with DELETE support
(copied from test_pyq_delete_log.py's own fake) since this file also exercises the existing
/admin/pyq-delete path the drawer's Delete button reuses.

Run with: python test_pyq_chapter_audit_review.py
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
    """PostgREST stand-in: eq./neq./in./is.null/not.is.null, composite `or=(a,b)`, count=exact,
    return=representation, and (new here) DELETE -- same filter support as
    test_pyq_chapter_audit.py's own fake, plus test_pyq_delete_log.py's DELETE handling so this
    file can also exercise /admin/pyq-delete and pyq_delete_log."""

    def __init__(self):
        self.tables = {"pyq": [], "pyq_delete_log": []}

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
        rep = "return=representation" in request.headers.get("prefer", "")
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
            sel = p.get("select")
            result = [{c: r.get(c) for c in sel.split(",")} for r in rows] if sel else rows
            return httpx.Response(200, json=copy.deepcopy(result) if rep else None)
        if method == "DELETE":
            rows = self.filtered(table, params)
            self.tables[table] = [r for r in self.tables[table] if r not in rows]
            return httpx.Response(200, json=copy.deepcopy(rows) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


DIAGRAM_COLS = ("diagram_url", "option_a_diagram_url", "option_b_diagram_url", "option_c_diagram_url", "option_d_diagram_url")


def pyq_row(*, subject="Physics", chapter="Current Electricity", class_=12,
            filename="28 Semiconductor Electronics.pdf", review_status="approved", **extra):
    row = {
        "id": str(uuid.uuid4()), "subject": subject, "chapter": chapter, "class": class_,
        "year": 2020, "question": f"Q {uuid.uuid4().hex[:8]}?", "option_a": "a", "option_b": "b",
        "option_c": "c", "option_d": "d", "correct_answer": "a", "is_active": True,
        "review_status": review_status, "uploaded_by": "admin", "uploader_name": None,
        "source_pdf_filename": filename, "source": "pyq", "language": "en",
        **{c: None for c in DIAGRAM_COLS},
    }
    row.update(extra)
    return row


def setup(rows=()):
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._admin_login_attempts.clear()
    server._rate_buckets.clear()
    server._rate_windows.clear()
    fake = FakeSupabase()
    fake.tables["pyq"] = list(rows)
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    client = TestClient(server.app)  # no `with`: skips startup hooks, nothing here needs them
    return client, fake


def test_requires_source_pdf_filename_or_no_chapter():
    print("\n# questions: requires source_pdf_filename or no_chapter -- never an unscoped dump")
    client, fake = setup([pyq_row()])
    r = client.get("/admin/pyq-chapter-audit/questions", headers=ADMIN).json()
    check("neither given -> error", "error" in r, r)
    r_both_modes = client.get("/admin/pyq-chapter-audit/questions",
                               params={"source_pdf_filename": "x.pdf", "chapter": "A", "no_chapter": "true"}, headers=ADMIN).json()
    check("chapter + no_chapter together -> error", "error" in r_both_modes, r_both_modes)
    r_bad_subject = client.get("/admin/pyq-chapter-audit/questions",
                                params={"no_chapter": "true", "subject": "Nope"}, headers=ADMIN).json()
    check("invalid subject -> error", "error" in r_bad_subject, r_bad_subject)
    r_bad_status = client.get("/admin/pyq-chapter-audit/questions",
                               params={"no_chapter": "true", "review_status": "bogus"}, headers=ADMIN).json()
    check("invalid review_status -> error", "error" in r_bad_status, r_bad_status)


def test_pdf_mode_returns_full_rows_with_options_and_pages():
    print("\n# questions: source_pdf_filename mode returns full option/diagram fields, paginated")
    rows = [pyq_row(filename="F.pdf", chapter="Current Electricity", option_a="opt-a", diagram_url="http://x/d.png")
            for _ in range(5)]
    other_pdf = [pyq_row(filename="OTHER.pdf", chapter="Atoms")]
    client, fake = setup(rows + other_pdf)
    r = client.get("/admin/pyq-chapter-audit/questions", params={"source_pdf_filename": "F.pdf", "limit": 2}, headers=ADMIN).json()
    check("total is 5 (scoped to F.pdf only)", r.get("total") == 5, r)
    check("page 1 returns 2 rows", len(r.get("rows", [])) == 2, r)
    check("a row carries option_a", r["rows"][0].get("option_a") == "opt-a", r["rows"][0])
    check("a row carries diagram_url", r["rows"][0].get("diagram_url") == "http://x/d.png", r["rows"][0])
    r_p2 = client.get("/admin/pyq-chapter-audit/questions", params={"source_pdf_filename": "F.pdf", "limit": 2, "offset": 2}, headers=ADMIN).json()
    ids_p1 = {row["id"] for row in r["rows"]}
    ids_p2 = {row["id"] for row in r_p2["rows"]}
    check("pages don't overlap", ids_p1.isdisjoint(ids_p2), (ids_p1, ids_p2))


def test_pdf_mode_chapter_filter_handles_commas_in_chapter_name():
    print("\n# questions: an exact chapter filter works even when the chapter name itself has a comma")
    comma_chapter = "Semiconductor Electronics: Materials, Devices and Simple Circuits"
    rows = [
        pyq_row(filename="F.pdf", chapter=comma_chapter),
        pyq_row(filename="F.pdf", chapter=comma_chapter),
        pyq_row(filename="F.pdf", chapter="Atoms"),
    ]
    client, fake = setup(rows)
    r = client.get("/admin/pyq-chapter-audit/questions", params={"source_pdf_filename": "F.pdf", "chapter": comma_chapter}, headers=ADMIN).json()
    check("only the 2 comma-chapter rows match (no PostgREST or= comma-splitting corruption)", r.get("total") == 2, r)
    check("every returned row has exactly that chapter", all(row["chapter"] == comma_chapter for row in r["rows"]), r)


def test_pdf_mode_no_chapter_bucket():
    print("\n# questions: source_pdf_filename + no_chapter scopes to that PDF's own chapter-less rows")
    rows = [
        pyq_row(filename="F.pdf", chapter=None),
        pyq_row(filename="F.pdf", chapter=""),
        pyq_row(filename="F.pdf", chapter="Atoms"),
        pyq_row(filename="OTHER.pdf", chapter=None),  # different PDF -- not counted
    ]
    client, fake = setup(rows)
    r = client.get("/admin/pyq-chapter-audit/questions", params={"source_pdf_filename": "F.pdf", "no_chapter": "true"}, headers=ADMIN).json()
    check("both null and empty-string chapter rows counted, scoped to F.pdf (2)", r.get("total") == 2, r)


def test_pdf_mode_exclude_chapter_includes_no_chapter_rows_and_handles_commas():
    print("\n# questions: exclude_chapter ('NOT in suggested chapter') also surfaces no-chapter rows, commas included")
    comma_chapter = "Semiconductor Electronics: Materials, Devices and Simple Circuits"
    rows = [
        pyq_row(filename="F.pdf", chapter=comma_chapter),       # the suggested chapter -- excluded
        pyq_row(filename="F.pdf", chapter=comma_chapter),       # also excluded
        pyq_row(filename="F.pdf", chapter="Atoms"),              # a different real chapter -- included
        pyq_row(filename="F.pdf", chapter=None),                 # no chapter at all -- included
    ]
    client, fake = setup(rows)
    r = client.get("/admin/pyq-chapter-audit/questions",
                    params={"source_pdf_filename": "F.pdf", "exclude_chapter": comma_chapter}, headers=ADMIN).json()
    check("2 rows left (the non-suggested chapter + the no-chapter row)", r.get("total") == 2, r)
    chapters = sorted((row.get("chapter") or "(none)") for row in r["rows"])
    check("exactly Atoms + no-chapter remain", chapters == ["(none)", "Atoms"], chapters)


def test_no_chapter_mode_filters_and_excludes_rejected():
    print("\n# questions: no_chapter (whole-bank) mode -- subject/review_status/source_pdf_filename filters, rejected excluded")
    rows = [
        pyq_row(subject="Biology", chapter=None, review_status="pending", filename="A.pdf"),
        pyq_row(subject="Biology", chapter=None, review_status="pending", filename="A.pdf"),
        pyq_row(subject="Physics", chapter=None, review_status="pending", filename="A.pdf"),
        pyq_row(subject="Biology", chapter=None, review_status="rejected", filename="A.pdf"),  # excluded -- base filter
        pyq_row(subject="Biology", chapter="Amines", review_status="pending", filename="A.pdf"),  # has a chapter -- never listed
    ]
    client, fake = setup(rows)
    r_all = client.get("/admin/pyq-chapter-audit/questions", params={"no_chapter": "true"}, headers=ADMIN).json()
    check("total excludes the rejected row and the one with a chapter (3)", r_all.get("total") == 3, r_all)
    r_bio = client.get("/admin/pyq-chapter-audit/questions", params={"no_chapter": "true", "subject": "Biology"}, headers=ADMIN).json()
    check("subject filter narrows to Biology's 2 chapter-less rows", r_bio.get("total") == 2, r_bio)
    r_file = client.get("/admin/pyq-chapter-audit/questions", params={"no_chapter": "true", "source_pdf_filename": "A.pdf"}, headers=ADMIN).json()
    check("source_pdf_filename filter still matches (all rows are A.pdf here)", r_file.get("total") == 3, r_file)


def test_active_and_source_base_filters_apply():
    print("\n# questions: inactive rows and non-pyq source rows are excluded, same as the rest of Chapter audit")
    rows = [
        pyq_row(filename="F.pdf", chapter=None, is_active=False),
        pyq_row(filename="F.pdf", chapter=None, source="mock"),
        pyq_row(filename="F.pdf", chapter=None),
    ]
    client, fake = setup(rows)
    r = client.get("/admin/pyq-chapter-audit/questions", params={"source_pdf_filename": "F.pdf", "no_chapter": "true"}, headers=ADMIN).json()
    check("only the one active pyq-source row is returned", r.get("total") == 1, r)


def test_contractor_key_rejected():
    print("\n# CONTRACTOR_PDF_KEY never works on /admin/pyq-chapter-audit/questions")
    client, fake = setup([pyq_row(filename="F.pdf", chapter=None)])
    resp = client.get("/admin/pyq-chapter-audit/questions", params={"no_chapter": "true"}, headers=CONTRACTOR)
    check("contractor key -> 401", resp.status_code == 401, resp.status_code)
    server._admin_login_attempts.clear()
    resp_no_key = client.get("/admin/pyq-chapter-audit/questions", params={"no_chapter": "true"})
    check("no key -> 401", resp_no_key.status_code == 401, resp_no_key.status_code)


def test_delete_path_the_drawer_reuses_writes_delete_log():
    print("\n# the drawer's Delete button reuses /admin/pyq-delete -- confirm that path still logs")
    row = pyq_row(filename="F.pdf", chapter=None, uploader_name="contractor_x")
    client, fake = setup([row])
    resp = client.delete(f"/admin/pyq-delete/{row['id']}", headers=ADMIN)
    check("delete succeeds", resp.status_code == 200 and resp.json().get("success") is True, resp.json())
    check("row is gone from the bank", all(r["id"] != row["id"] for r in fake.tables["pyq"]), fake.tables["pyq"])
    # The log insert is fire-and-forget (asyncio.create_task) -- TestClient's sync call already
    # ran its event loop to completion (including scheduled tasks) by the time .json() returns,
    # same assumption test_pyq_delete_log.py's own TestClient-based 401 checks rely on.
    log_rows = [l for l in fake.tables["pyq_delete_log"] if l.get("pyq_id") == row["id"]]
    check("pyq_delete_log got one row for it", len(log_rows) == 1, fake.tables["pyq_delete_log"])


def main():
    tests = [
        test_requires_source_pdf_filename_or_no_chapter,
        test_pdf_mode_returns_full_rows_with_options_and_pages,
        test_pdf_mode_chapter_filter_handles_commas_in_chapter_name,
        test_pdf_mode_no_chapter_bucket,
        test_pdf_mode_exclude_chapter_includes_no_chapter_rows_and_handles_commas,
        test_no_chapter_mode_filters_and_excludes_rejected,
        test_active_and_source_base_filters_apply,
        test_contractor_key_rejected,
        test_delete_path_the_drawer_reuses_writes_delete_log,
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
