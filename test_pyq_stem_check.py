"""Tests for the "OCR wrapped the whole stem in $$...$$, words run together" safety net
(question_math_repair.py's stem_has_ocr_math_wrap_issue/repair_stem_math_wrap), built from the
real 2026-12-31 Thermodynamics batch (10 pending Physics rows, one contractor), plus the new
GET /admin/pyq-stem-check-count endpoint and every save path that now calls the repair.

Pure-function tests need no network at all. Endpoint tests use the same offline fake-Supabase
approach as test_contractor_mock_queue.py/test_mock_delete.py: server.async_client is swapped for
an httpx client backed by an in-memory PostgREST stand-in, and _embed_pyq_row_background is
stubbed out (same reasoning as test_pyq_upload_log.py) so a real bulk-create call stays fully
offline -- no real AI call anywhere in this file.

Run with: python test_pyq_stem_check.py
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
from process_pyq_vision import build_extraction_prompt
from question_math_repair import repair_stem_math_wrap, stem_has_ocr_math_wrap_issue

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

# The 3 real stems from the 2026-12-31 Physics Thermodynamics batch (already repaired by hand in
# production -- kept here only as plain ASCII test fixtures, never re-saved).
REAL_STEM_1 = "$$Anidealgasundergoingadiabaticchangehasthefollowingpressure-temperaturerelationship$$"
REAL_STEM_2 = "$$AsampleofgasexpandsfromvolumeV_1toV_2.Theamountofworkdonebythegasisgreatestwhentheexpansionis$$"
REAL_STEM_3 = "$$Iftheratioofspecificheatofagasatconstantpressuretothatatconstantvolumeis\\gamma,thechangeininternalenergyiszero$$"


# ---------------------------------------------------------------- pure functions (no network)

def test_real_stems_are_detected_and_left_unrepaired():
    print("\n# The 3 real broken stems: detected, and NOT silently guessed at (lost spacing isn't deterministic)")
    for stem in (REAL_STEM_1, REAL_STEM_2, REAL_STEM_3):
        check(f"flagged: {stem[:40]}...", stem_has_ocr_math_wrap_issue(stem), stem)
        repaired, needs_check = repair_stem_math_wrap(stem)
        check("repair leaves the text byte-for-byte unchanged (no half-fixed guess)", repaired == stem, repaired)
        check("repair flags it for a human", needs_check is True, needs_check)


def test_normal_stem_with_inline_math_untouched():
    print("\n# An ordinary stem with real inline math is never flagged")
    stem = "A particle moves with velocity $v$ in a straight line. What is its acceleration?"
    check("not flagged", not stem_has_ocr_math_wrap_issue(stem), stem)
    repaired, needs_check = repair_stem_math_wrap(stem)
    check("unchanged", repaired == stem, repaired)
    check("not flagged", needs_check is False, needs_check)


def test_whole_wrap_with_intact_spacing_is_deterministically_repaired():
    print("\n# A whole-stem $$ wrap with spacing still intact IS safely, deterministically fixable")
    stem = "$$ This is a perfectly normal sentence with spaces in it $$"
    check("flagged before repair (still a whole-stem wrap)", stem_has_ocr_math_wrap_issue(stem), stem)
    repaired, needs_check = repair_stem_math_wrap(stem)
    check("the $$ wrapper is stripped", repaired == "This is a perfectly normal sentence with spaces in it", repaired)
    check("not flagged after repair", needs_check is False, needs_check)
    check("the repaired text itself no longer trips the detector", not stem_has_ocr_math_wrap_issue(repaired), repaired)


def test_two_separate_legit_math_spans_are_not_mistaken_for_one_whole_wrap():
    print("\n# Two separate, legitimate $$...$$ spans with prose between them are left alone")
    stem = "Given $$E=mc^2$$ find the value of $$F=ma$$ for this system please explain your reasoning"
    check("not flagged", not stem_has_ocr_math_wrap_issue(stem), stem)
    repaired, needs_check = repair_stem_math_wrap(stem)
    check("unchanged", repaired == stem, repaired)
    check("not flagged", needs_check is False, needs_check)


def test_long_no_space_run_without_any_dollar_wrap_is_still_flagged():
    print("\n# A 35+ char no-space run is flagged even with no $$ wrapper at all")
    stem = "Thisisaveryverylongrunonwordwithnospacesatallinsideit and the rest of the question is fine"
    check("flagged", stem_has_ocr_math_wrap_issue(stem), stem)
    repaired, needs_check = repair_stem_math_wrap(stem)
    check("unchanged (no wrapper to peel, and the run can't be guessed)", repaired == stem, repaired)
    check("flagged for a human", needs_check is True, needs_check)


def test_short_text_and_empty_text_never_flagged():
    print("\n# Empty/short text, and a bare empty-ish $$ wrap, never crash or false-positive")
    check("None", stem_has_ocr_math_wrap_issue(None) is False)
    check("empty string", stem_has_ocr_math_wrap_issue("") is False)
    check("short plain word", not stem_has_ocr_math_wrap_issue("Photosynthesis"))
    check("bare $$$$ (len<=4) is not treated as a wrap", not stem_has_ocr_math_wrap_issue("$$$$"))
    repaired, needs_check = repair_stem_math_wrap(None)
    check("repair(None) is a safe no-op", repaired is None and needs_check is False)


def test_vision_fallback_prompt_now_has_math_formatting_guidance():
    print("\n# build_extraction_prompt (the vision-fallback path's own prompt): root-cause fix --")
    print("# it used to give the model NO math-formatting rule at all, unlike every other extraction prompt")
    prompt = build_extraction_prompt("Physics")
    check("tells the model to wrap only the math part in single $", "wrap ONLY the mathematical part in single dollar signs" in prompt, prompt)
    check("explicitly forbids wrapping a whole question in $$", "Never wrap an entire question" in prompt, prompt)


# ---------------------------------------------------------------- endpoint / save-path tests

class FakeSupabase:
    """Same shape as test_contractor_mock_queue.py's: eq/neq/in/ilike/gte/lt, "not." negation,
    "or" grouping, GET/POST/PATCH on the pyq table."""

    def __init__(self):
        self.tables = {"pyq": [], "pyq_upload_log": []}
        self.missing_tables = set()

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
        params = list(request.url.params.multi_items())
        p = dict(params)
        if method == "GET":
            rows = self.filtered(table, params)
            total = len(rows)
            headers = {}
            if "count=exact" in request.headers.get("prefer", ""):
                headers["content-range"] = f"0-{max(total - 1, 0)}/{total}"
            offset = int(p.get("offset") or 0)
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
        if method == "POST":
            out = []
            for item in body if isinstance(body, list) else [body]:
                row = dict(item)
                row.setdefault("id", str(uuid.uuid4()))
                row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                row.setdefault("source", "pyq")
                self.tables.setdefault(table, []).append(row)
                out.append(row)
            return httpx.Response(201, json=copy.deepcopy(out) if rep else None)
        if method == "PATCH":
            rows = self.filtered(table, params)
            for r in rows:
                r.update(body)
            return httpx.Response(200, json=copy.deepcopy(rows) if rep else None)
        raise AssertionError(f"fake PostgREST: unsupported {method}")


async def _noop_embed(*args, **kwargs):
    pass


def pyq_row(**extra):
    row = {
        "id": str(uuid.uuid4()), "subject": "Physics", "chapter": "Thermodynamics", "class": 12,
        "year": 2020, "question": "q?", "option_a": "a", "option_b": "b", "option_c": "c",
        "option_d": "d", "correct_answer": "a", "has_diagram": False, "is_active": True,
        "review_status": "pending", "source": "pyq", "uploader_name": None,
    }
    row.update(extra)
    return row


def setup():
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    server.ADMIN_PASSWORD = ADMIN_KEY
    server._embed_pyq_row_background = _noop_embed
    server._PYQ_FIX_CYCLE_COLUMNS_STATE["exists"] = False
    return fake


def admin_post(client, path, body):
    return client.post(path, json=body, headers={**ADMIN, "Content-Type": "application/json"})


def test_bulk_create_repairs_a_fully_recoverable_wrap_and_leaves_a_broken_one_unblocked():
    print("\n# POST /admin/pyq-bulk-create: a fixable whole-wrap is repaired; the real broken stems save unblocked, unchanged")
    setup()
    tc = TestClient(server.app)
    body = {
        "questions": [
            {"subject": "Physics", "question": "$$ A spaced out sentence with no real math at all $$",
             "option_a": "a", "option_b": "b", "option_c": "c", "option_d": "d", "correct_answer": "a"},
            {"subject": "Physics", "question": REAL_STEM_1,
             "option_a": "a", "option_b": "b", "option_c": "c", "option_d": "d", "correct_answer": "a"},
        ],
        "allow_duplicate": True,
    }
    res = admin_post(tc, "/admin/pyq-bulk-create", body)
    data = res.json()
    check("no error", not data.get("error"), data)
    created = data.get("created") or []
    check("both rows created (upload is never blocked)", len(created) == 2, data)
    if len(created) == 2:
        check("the fixable wrap was repaired (no $$, spaces intact)",
              created[0]["question"] == "A spaced out sentence with no real math at all", created[0])
        check("the genuinely broken stem was saved completely unchanged, not a half-fix",
              created[1]["question"] == REAL_STEM_1, created[1])


def test_contractor_pyq_fix_applies_the_same_safety_net():
    print("\n# PATCH /contractor/pyq-fix/{id}: the same whole-wrap repair runs on resubmit")
    fake = setup()
    row = pyq_row(review_status="needs_fix", uploader_name=server.CONTRACTOR_UPLOADER_NAME)
    fake.tables["pyq"] = [row]

    async def run():
        body = server.ContractorPyqFix(question="$$ Another clean sentence with real spacing $$")
        result = await server.contractor_pyq_fix(row["id"], body, source="pyq", _=None)
        check("no error", "error" not in result, result)
        check("the wrapper was stripped", result["updated"]["question"] == "Another clean sentence with real spacing", result)

    asyncio.run(run())


def test_admin_pyq_update_applies_the_same_safety_net():
    print("\n# PATCH /admin/pyq-update/{id}: the same whole-wrap repair runs on a direct admin edit")
    fake = setup()
    row = pyq_row()
    fake.tables["pyq"] = [row]

    async def run():
        body = server.AdminPyqUpdate(question="$$ Yet another clean, properly spaced sentence here $$")
        result = await server.admin_pyq_update(row["id"], body, _=None)
        check("no error", "error" not in result, result)
        updated = result.get("updated")
        row_out = updated[0] if isinstance(updated, list) else updated
        check("the wrapper was stripped", row_out["question"] == "Yet another clean, properly spaced sentence here", row_out)

    asyncio.run(run())


def test_stem_check_count_endpoint_counts_only_matching_active_pyq_rows():
    print("\n# GET /admin/pyq-stem-check-count: counts only active source=pyq rows matching the pattern")
    fake = setup()
    fake.tables["pyq"] = [
        pyq_row(question=REAL_STEM_1),
        pyq_row(question=REAL_STEM_2),
        pyq_row(question="A perfectly normal question with spaces."),
        pyq_row(question=REAL_STEM_3, is_active=False),  # inactive -- excluded
        pyq_row(question=REAL_STEM_1, source="mock"),  # mock -- excluded, same scope as /admin/pyq-stats
    ]
    tc = TestClient(server.app)
    res = tc.get("/admin/pyq-stem-check-count", headers=ADMIN)
    data = res.json()
    check("no error", not data.get("error"), data)
    check("counts exactly the 2 active, source=pyq, matching rows", data.get("count") == 2, data)


def test_stem_check_count_auth():
    print("\n# GET /admin/pyq-stem-check-count: admin ok, contractor key and no key rejected")
    setup()
    server.CONTRACTOR_PDF_KEY = "test-contractor-key"
    tc = TestClient(server.app)
    check("no key -> 401", tc.get("/admin/pyq-stem-check-count").status_code == 401)
    check("contractor key -> 401", tc.get("/admin/pyq-stem-check-count", headers={"X-Admin-Key": server.CONTRACTOR_PDF_KEY}).status_code == 401)
    check("admin key -> 200", tc.get("/admin/pyq-stem-check-count", headers=ADMIN).status_code == 200)


def test_pyq_search_warning_flags_a_broken_stem():
    print("\n# _pyq_basic_warnings: flags a broken stem with the 'Check text' warning")
    warnings = server._pyq_basic_warnings(pyq_row(question=REAL_STEM_2, correct_answer="a", chapter="Thermodynamics"))
    codes = [w["code"] for w in warnings]
    check("stem_text warning present", "stem_text" in codes, warnings)
    clean_warnings = server._pyq_basic_warnings(pyq_row(question="A clean, normal question stem.", correct_answer="a", chapter="Thermodynamics"))
    check("no stem_text warning on a clean stem", "stem_text" not in [w["code"] for w in clean_warnings], clean_warnings)


def main():
    test_real_stems_are_detected_and_left_unrepaired()
    test_normal_stem_with_inline_math_untouched()
    test_whole_wrap_with_intact_spacing_is_deterministically_repaired()
    test_two_separate_legit_math_spans_are_not_mistaken_for_one_whole_wrap()
    test_long_no_space_run_without_any_dollar_wrap_is_still_flagged()
    test_short_text_and_empty_text_never_flagged()
    test_vision_fallback_prompt_now_has_math_formatting_guidance()
    test_bulk_create_repairs_a_fully_recoverable_wrap_and_leaves_a_broken_one_unblocked()
    test_contractor_pyq_fix_applies_the_same_safety_net()
    test_admin_pyq_update_applies_the_same_safety_net()
    test_stem_check_count_endpoint_counts_only_matching_active_pyq_rows()
    test_stem_check_count_auth()
    test_pyq_search_warning_flags_a_broken_stem()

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
