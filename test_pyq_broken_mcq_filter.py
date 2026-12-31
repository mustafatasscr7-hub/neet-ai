"""Regression test for the broken-MCQ safety net: an approved, active MCQ row with a blank option
(no text and no diagram for that option) must never reach a student, on any path, even though it
passes every existing review-gate check (review_status=approved, is_active=true). See the 2026-12
audit that found 14 such rows already live and moved them to review_status='needs_fix' -- this is
the net that stops a future one from slipping through the same way.

Run with: python test_pyq_broken_mcq_filter.py
Same offline fake-Supabase approach as test_pyq_review_gate.py (a fresh, self-contained fake here
rather than importing that file's, matching the existing convention of test_pyq_mock_filter_exclusion.py
having its own fake too).

Covers:
  * is_renderable_mcq: blank option text with and without a diagram, whitespace-only text, all
    four options present, a non-MCQ question_type, a missing/null question_type;
  * /pyq-chapters: the per-chapter count and the subject total both exclude a broken row;
  * /pyq-browse: the paged branch's questions/total_count/has_more all exclude a broken row;
  * POST /mock-tests/attempts kind=random: a broken row is never served, and -- since the random
    sampler already over-fetches -- the other, genuinely renderable rows in the same pool fill the
    full requested count (the "refill from pool" behavior);
  * POST /mock-tests/attempts kind=personalised: `available` and the returned questions both
    exclude the broken row;
  * POST /mock-tests/attempts kind=personalised_catalog: a fixed, curated set with no pool to
    refill from just shrinks by one rather than crashing or leaking the broken row;
  * /admin/pyq-search: an admin can still find the broken row by id (admins must keep seeing and
    fixing these rows).
"""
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


ADMIN_KEY = "test-admin-key"
ADMIN = {"X-Admin-Key": ADMIN_KEY}
UID = "aaaaaaaa-0000-4000-8000-00000000000a"
AUTH = {"Authorization": "Bearer token-a"}
CHAPTER = "Human Reproduction"


# ---------------------------------------------------------------- fake Supabase
class FakeSupabase:
    """Minimal PostgREST stand-in: pyq, personalised_test_sets, mock_test_attempts -- just enough
    for the endpoints this file exercises. Unlike test_pyq_review_gate.py's fake, review_status/
    is_active are never the point of this file's own assertions (every seeded row here is already
    approved+active, same as a real row the 14-row audit found) -- the point is is_renderable_mcq
    itself, so the fake's filtering logic stays deliberately simple."""

    def __init__(self):
        self.tables = {t: [] for t in ("pyq", "personalised_test_sets", "mock_test_attempts")}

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
        if op == "in":
            return str(value) in [a.strip() for a in arg.strip("()").split(",")]
        raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")

    @staticmethod
    def _split_top_level(s):
        """Splits a comma-separated filter-group string on top-level commas only, so a nested
        "or(...)"/"and(...)" group's own internal commas aren't mistaken for the outer group's
        separators -- same helper test_pyq_mock_filter_exclusion.py already uses for the same
        reason (admin_pyq_search's exclude-rejected group nests an or(...) inside its and=(...))."""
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

    def _eval_group(self, row, expr):
        expr = expr.strip()
        if expr.startswith("and(") and expr.endswith(")"):
            return all(self._eval_group(row, part) for part in self._split_top_level(expr[4:-1]))
        if expr.startswith("or(") and expr.endswith(")"):
            return any(self._eval_group(row, part) for part in self._split_top_level(expr[3:-1]))
        col, _, rest = expr.partition(".")
        return self.matches(row, col, rest)

    def filtered(self, table, params):
        rows = self.tables[table]
        for field, cond in params:
            if field in ("select", "order", "limit", "offset"):
                continue
            if field in ("and", "or"):
                rows = [r for r in rows if self._eval_group(r, f"{field}{cond}")]
                continue
            rows = [r for r in rows if self.matches(r, field, cond)]
        return rows

    def handle(self, request):
        path = request.url.path
        if path == "/auth/v1/user":
            ok = request.headers.get("authorization", "") == "Bearer token-a"
            return httpx.Response(200, json={"id": UID}) if ok else httpx.Response(401, json={"msg": "bad jwt"})
        assert path.startswith("/rest/v1/"), path
        table = path[len("/rest/v1/"):]
        method = request.method
        params = list(request.url.params.multi_items())
        p = dict(params)
        headers = {}
        if method == "GET":
            rows = self.filtered(table, params)
            total = len(rows)
            offset = int(p.get("offset", 0))
            rng = request.headers.get("range")
            if rng:
                start, _, end = rng.partition("-")
                rows = rows[int(start): int(end) + 1]
            else:
                rows = rows[offset:]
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
                row.setdefault("id", str(uuid.uuid4()) if table == "pyq" else len(self.tables[table]) + 1)
                row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                if table == "mock_test_attempts":
                    for col in ("submitted_at", "answers", "is_late", "result_id", "mock_test_id", "mock_name"):
                        row.setdefault(col, None)
                    row.setdefault("started_at", datetime.now(timezone.utc).isoformat())
                self.tables[table].append(row)
                out.append(row)
            return httpx.Response(201, json=copy.deepcopy(out) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


def pyq_row(*, subject="Biology", chapter=CHAPTER, broken=False, broken_field="option_a", **extra):
    """An approved, active row -- same shape the 14-row audit found broken ones among. `broken`
    blanks one option (default option_a) with no diagram for it either; every other field stays a
    normal, renderable MCQ."""
    row = {
        "id": str(uuid.uuid4()), "subject": subject, "chapter": chapter, "class": 12, "year": 2020,
        "question": f"question {uuid.uuid4().hex[:6]} about gametogenesis?",
        "option_a": "Spermatogonia", "option_b": "Oogonia", "option_c": "Sertoli cells", "option_d": "Leydig cells",
        "correct_answer": "a", "difficulty": "Easy", "diagram_url": None,
        "option_a_diagram_url": None, "option_b_diagram_url": None, "option_c_diagram_url": None,
        "option_d_diagram_url": None, "is_active": True, "review_status": "approved",
        "question_type": "mcq", "source": "pyq", "language": "en",
    }
    if broken:
        row[broken_field] = ""
        row[f"{broken_field}_diagram_url"] = None
    row.update(extra)
    return row


def reset_limits():
    server._rate_buckets.clear()
    server._rate_windows.clear()


@pytest.fixture(scope="module")
def _seeded():
    before = len(_failed)
    f = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(f.handle))
    server.ADMIN_PASSWORD = ADMIN_KEY
    yield f
    assert_no_new_check_failures(_failed, before)


@pytest.fixture(scope="module")
def fake(_seeded):
    return _seeded


@pytest.fixture(scope="module")
def client(fake):
    return TestClient(server.app)


# ---------------------------------------------------------------- is_renderable_mcq unit tests
def test_is_renderable_mcq():
    print("\n# is_renderable_mcq: pure unit tests")
    check("all four options present -> renderable", server.is_renderable_mcq(pyq_row()))
    check("blank option_a text, no diagram -> NOT renderable", not server.is_renderable_mcq(pyq_row(broken=True)))
    check("whitespace-only option_b, no diagram -> NOT renderable",
          not server.is_renderable_mcq(pyq_row(option_b="   ")))
    check("blank option_c text but WITH a diagram -> still renderable",
          server.is_renderable_mcq(pyq_row(option_c="", option_c_diagram_url="https://x/img.png")))
    check("whitespace-only option_d but WITH a diagram -> still renderable",
          server.is_renderable_mcq(pyq_row(option_d="   ", option_d_diagram_url="https://x/img.png")))
    check("non-MCQ question_type with a blank option -> exempt, still renderable",
          server.is_renderable_mcq(pyq_row(question_type="match_column", option_a="")))
    check("null question_type with a blank option -> treated as MCQ, NOT renderable",
          not server.is_renderable_mcq(pyq_row(question_type=None, option_a="")))
    check("missing question_type key entirely with a blank option -> treated as MCQ, NOT renderable",
          not server.is_renderable_mcq({k: v for k, v in pyq_row(option_a="").items() if k != "question_type"}))
    check("uppercase/mixed-case 'MCQ' question_type still recognized as MCQ",
          not server.is_renderable_mcq(pyq_row(question_type="MCQ", option_a="")))
    check("a missing diagram-url key entirely (not just None) reads as blank, same as None",
          not server.is_renderable_mcq({k: v for k, v in pyq_row(broken=True).items() if k != "option_a_diagram_url"}))
    check("two blank options at once -> still just NOT renderable (not a crash)",
          not server.is_renderable_mcq(pyq_row(option_a="", option_b="")))


# ---------------------------------------------------------------- counts exclude a broken row
def test_counts_exclude_broken_row(client, fake):
    print("\n# /pyq-chapters and /pyq-browse: counts/totals exclude a broken row")
    fake.tables["pyq"] = [pyq_row(subject="Physics", chapter="Optics") for _ in range(4)]
    broken = pyq_row(subject="Physics", chapter="Optics", broken=True)
    fake.tables["pyq"].append(broken)

    r = client.get("/pyq-chapters", params={"subject": "Physics"}).json()
    check("pyq-chapters total excludes the broken row", r.get("total") == 4, r)
    check("pyq-chapters per-chapter count excludes the broken row",
          r.get("chapters") == [{"name": "Optics", "count": 4}], r)

    r = client.get("/pyq-browse", params={"subject": "Physics", "chapter": "Optics", "limit": 50, "offset": 0}).json()
    check("pyq-browse (paged) total_count excludes the broken row", r.get("total_count") == 4, r)
    check("pyq-browse (paged) never returns the broken row's id",
          broken["id"] not in {q["id"] for q in r.get("questions", [])}, r)
    check("pyq-browse (paged) has_more is false once the 4 renderable rows all fit on one page",
          r.get("has_more") is False, r)

    r = client.get("/pyq-browse", params={"subject": "Physics", "chapter": "Optics"}).json()
    check("pyq-browse (unpaged, legacy shape) also excludes the broken row",
          len(r.get("questions", [])) == 4 and broken["id"] not in {q["id"] for q in r["questions"]}, r)


# ---------------------------------------------------------------- mock/personalised builds
def test_random_mock_refills_from_pool(client, fake):
    print("\n# POST /mock-tests/attempts kind=random: a broken row is dropped and the pool refills")
    # Exactly 91 approved Biology rows, one broken -- the sampler wants 90, so this proves both
    # "never includes the broken one" AND "the other 90 genuinely renderable rows still fill the
    # full requested count" in one seed, rather than just silently returning 89.
    fake.tables["pyq"] = [pyq_row(subject="Biology") for _ in range(90)]
    broken = pyq_row(subject="Biology", broken=True)
    fake.tables["pyq"].append(broken)

    reset_limits()
    r = client.post("/mock-tests/attempts", json={"kind": "random"}, headers=AUTH)
    body = r.json()
    ids = {q["id"] for q in body.get("questions", [])}
    check("random mock build starts fine (200)", r.status_code == 200, (r.status_code, body))
    check("random mock build never includes the broken row", broken["id"] not in ids, ids)
    check("random mock build still reaches the full 90 Biology questions (refilled from the pool)",
          len(ids) == 90, len(ids))


def test_personalised_build_excludes_broken_row(client, fake):
    print("\n# POST /mock-tests/attempts kind=personalised: available + questions exclude a broken row")
    fake.tables["pyq"] = [pyq_row(subject="Chemistry") for _ in range(5)]
    broken = pyq_row(subject="Chemistry", broken=True)
    fake.tables["pyq"].append(broken)

    reset_limits()
    r = client.post("/mock-tests/attempts",
                     json={"kind": "personalised", "selections": [{"subject": "Chemistry", "chapters": []}], "count": 50},
                     headers=AUTH)
    body = r.json()
    ids = {q["id"] for q in body.get("questions", [])}
    check("personalised build starts fine (200)", r.status_code == 200, (r.status_code, body))
    check("personalised build's `available` excludes the broken row", body.get("available") == 5, body)
    check("personalised build never includes the broken row", broken["id"] not in ids, ids)
    check("personalised build returns all 5 renderable rows", len(ids) == 5, ids)

    # The legacy (non-attempt) endpoint runs the same sampler -- same exclusion, same `available`.
    reset_limits()
    r = client.post("/personalised-test-questions",
                     json={"selections": [{"subject": "Chemistry", "chapters": []}], "count": 50}).json()
    check("legacy /personalised-test-questions also excludes the broken row and available=5",
          r.get("available") == 5 and broken["id"] not in {q["id"] for q in r.get("questions", [])}, r)


def test_personalised_catalog_shrinks_without_crashing(client, fake):
    print("\n# POST /mock-tests/attempts kind=personalised_catalog: a fixed set shrinks, never crashes")
    fake.tables["pyq"] = [pyq_row(subject="Physics") for _ in range(3)]
    broken = pyq_row(subject="Physics", broken=True)
    fake.tables["pyq"].append(broken)
    all_ids = [r["id"] for r in fake.tables["pyq"]]
    fake.tables["personalised_test_sets"] = [
        {"subject": "Physics", "test_number": 1, "title": "Physics set 1", "question_ids": all_ids}
    ]

    reset_limits()
    r = client.post("/mock-tests/attempts",
                     json={"kind": "personalised_catalog", "subject": "Physics", "test_number": 1},
                     headers=AUTH)
    body = r.json()
    ids = {q["id"] for q in body.get("questions", [])}
    check("personalised_catalog build starts fine (200), no crash", r.status_code == 200, (r.status_code, body))
    check("personalised_catalog build drops the broken row even though the set lists it",
          broken["id"] not in ids, ids)
    check("personalised_catalog build has exactly the 3 renderable rows (fixed set just shrank by one)",
          len(ids) == 3, ids)

    # The legacy (non-attempt) endpoint reads the same fixed set the same way.
    r = client.post("/personalised-catalog-start", json={"subject": "Physics", "test_number": 1}).json()
    check("legacy /personalised-catalog-start also drops the broken row without crashing",
          broken["id"] not in {q["id"] for q in r.get("questions", [])} and len(r.get("questions", [])) == 3, r)


# ---------------------------------------------------------------- admin must still see it
def test_admin_still_sees_broken_row(client, fake):
    print("\n# /admin/pyq-search: admins must still see (and be able to fix) a broken row")
    fake.tables["pyq"] = [pyq_row(subject="Biology", broken=True)]
    broken_id = fake.tables["pyq"][0]["id"]

    r = client.get("/admin/pyq-search", params={"id": broken_id}, headers=ADMIN).json()
    rows = r.get("rows", [])
    check("admin search finds the broken row by id", any(row.get("id") == broken_id for row in rows), r)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    f = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(f.handle))
    server.ADMIN_PASSWORD = ADMIN_KEY
    c = TestClient(server.app)
    test_is_renderable_mcq()
    test_counts_exclude_broken_row(c, f)
    test_random_mock_refills_from_pool(c, f)
    test_personalised_build_excludes_broken_row(c, f)
    test_personalised_catalog_shrinks_without_crashing(c, f)
    test_admin_still_sees_broken_row(c, f)
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)
