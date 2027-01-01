"""Tests for the leaked-AI-artifact cleanup (question_math_repair.py's strip_ai_leak_artifacts/
has_ai_leak_artifacts): a citation marker like "[cite: 18]" (from a retrieval/grounding tool) or
a stray triple-backtick code fence, stripped from pyq.question/option_a-d on every save path --
built from the real example seen in the data, an option stored as
  $$Internal energy\n```[cite: 18]$$

Pure-function tests need no network at all. Endpoint tests use the same offline fake-Supabase
approach as test_pyq_stem_check.py/test_contractor_mock_queue.py: server.async_client is swapped
for an httpx client backed by an in-memory PostgREST stand-in, and _embed_pyq_row_background is
stubbed out so a real bulk-create call stays fully offline -- no real AI call anywhere here.

Run with: python test_pyq_ai_artifact_cleanup.py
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
from process_pyq_scanned import build_scanned_page_prompt, build_scanned_page_prompt_hindi
from process_pyq_vision import build_extraction_prompt, build_text_extraction_prompt
from question_math_repair import has_ai_leak_artifacts, strip_ai_leak_artifacts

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

# The real example: an option saved with a leaked citation marker inside a $$...$$ wrap.
REAL_OPTION = "$$Internal energy\n```[cite: 18]$$"


# ---------------------------------------------------------------- pure functions (no network)

def test_real_example_is_cleaned_to_the_intended_value():
    print("\n# The real leaked example is cleaned to what it obviously meant to say")
    check("detected", has_ai_leak_artifacts(REAL_OPTION), REAL_OPTION)
    cleaned = strip_ai_leak_artifacts(REAL_OPTION)
    check("cleaned to a plain $$-wrapped value with the fence/citation gone", cleaned == "$$Internal energy$$", cleaned)
    check("the cleaned text no longer trips the detector", not has_ai_leak_artifacts(cleaned), cleaned)


def test_citation_mid_sentence_and_multiple_citations():
    print("\n# A citation mid-sentence, and several citations in a row, both clean up properly")
    check("mid-sentence", strip_ai_leak_artifacts("Normal text [cite: 42] with a citation mid sentence.")
          == "Normal text with a citation mid sentence.")
    check("multiple in a row", strip_ai_leak_artifacts("Multiple [cite: 1][cite: 2, 3] citations together.")
          == "Multiple citations together.")
    check("case-insensitive marker", has_ai_leak_artifacts("Something [CITE: 9] here"))


def test_cite_start_marker_is_cleaned():
    print("\n# The colon-less \"[cite_start]\" marker (no id list) is also stripped")
    check("detected", has_ai_leak_artifacts("Something [cite_start]is cited here."))
    check("stripped", strip_ai_leak_artifacts("Something [cite_start]is cited here.")
          == "Something is cited here.")
    check("case-insensitive", has_ai_leak_artifacts("[CITE_START]leading marker"))
    check("paired with a trailing [cite: N] in the same sentence",
          strip_ai_leak_artifacts("[cite_start]The mitochondria is the powerhouse. [cite: 5]")
          == "The mitochondria is the powerhouse.")
    check("an unrelated bracket is never touched",
          not has_ai_leak_artifacts("[citeword] and [citation needed] are not this marker"))


def test_code_fence_alone_is_cleaned():
    print("\n# A stray code fence (with or without a language tag) is stripped, content inside kept")
    check("bare fence", has_ai_leak_artifacts("before ``` after"))
    check("fence with language tag", strip_ai_leak_artifacts("```python\ncode here\n```") == "code here")


def test_clean_text_is_never_touched():
    print("\n# Ordinary clean text (including real math) is returned byte-for-byte unchanged")
    clean = "A perfectly normal question with $x^2$ math and no artifacts at all."
    check("not detected", not has_ai_leak_artifacts(clean))
    check("unchanged", strip_ai_leak_artifacts(clean) == clean)


def test_empty_and_none_are_safe():
    print("\n# Empty/None text never crashes either function")
    check("None not detected", has_ai_leak_artifacts(None) is False)
    check("empty string not detected", has_ai_leak_artifacts("") is False)
    check("strip(None) is a safe no-op", strip_ai_leak_artifacts(None) is None)
    check("strip('') is a safe no-op", strip_ai_leak_artifacts("") == "")


def test_every_vision_prompt_now_warns_against_citations_and_fences():
    print("\n# Every extraction prompt (text-layer, image-fallback, scanned, scanned-Hindi) now forbids citations/fences")
    prompts = {
        "build_extraction_prompt": build_extraction_prompt("Physics"),
        "build_text_extraction_prompt": build_text_extraction_prompt("Physics"),
        "build_scanned_page_prompt": build_scanned_page_prompt("Physics"),
        "build_scanned_page_prompt_hindi": build_scanned_page_prompt_hindi("Physics"),
    }
    for name, prompt in prompts.items():
        check(f"{name} mentions [cite: ...]", "[cite:" in prompt, prompt)
        check(f"{name} mentions [cite_start]", "[cite_start]" in prompt, prompt)
        check(f"{name} forbids code fences", "```" in prompt, prompt)


# ---------------------------------------------------------------- endpoint / save-path tests

class FakeSupabase:
    """Same shape as test_pyq_stem_check.py's."""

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
        else:
            raise AssertionError(f"fake PostgREST: unsupported filter {field}={cond}")
        return (not result) if negate else result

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
            if p.get("limit"):
                rows = rows[: int(p["limit"])]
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


def test_bulk_create_strips_leaked_artifacts_from_question_and_options():
    print("\n# POST /admin/pyq-bulk-create: citation/fence leftovers are stripped from the stem and every option")
    setup()
    tc = TestClient(server.app)
    body = {
        "questions": [{
            "subject": "Physics",
            "question": "What is internal energy [cite: 1]?",
            "option_a": REAL_OPTION, "option_b": "b", "option_c": "c", "option_d": "d",
            "correct_answer": "a",
        }],
        "allow_duplicate": True,
    }
    res = admin_post(tc, "/admin/pyq-bulk-create", body)
    data = res.json()
    check("no error", not data.get("error"), data)
    created = (data.get("created") or [None])[0]
    check("question cleaned", created and created["question"] == "What is internal energy?", created)
    check("option_a cleaned", created and created["option_a"] == "$$Internal energy$$", created)


def test_contractor_pyq_fix_strips_leaked_artifacts():
    print("\n# PATCH /contractor/pyq-fix/{id}: the same cleanup runs on resubmit")
    fake = setup()
    row = pyq_row(review_status="needs_fix", uploader_name=server.CONTRACTOR_UPLOADER_NAME)
    fake.tables["pyq"] = [row]

    async def run():
        body = server.ContractorPyqFix(option_b=REAL_OPTION)
        result = await server.contractor_pyq_fix(row["id"], body, source="pyq", _=None)
        check("no error", "error" not in result, result)

    asyncio.run(run())
    check("option_b stored cleaned", fake.tables["pyq"][0]["option_b"] == "$$Internal energy$$", fake.tables["pyq"])


def test_mock_question_add_strips_leaked_artifacts():
    print("\n# POST /contractor/mock-question-add: the same cleanup runs on a brand-new mock question")
    fake = setup()

    async def run():
        body = server.MockQuestionAddRequest(
            mock_name="Mock Test 1", mock_position=1,
            question="A clean stem [cite: 5]",
            option_a=REAL_OPTION, option_b="b", option_c="c", option_d="d",
            correct_answer="",
        )
        return await server._mock_question_add_row(body, uploaded_by="contractor", default_uploader_name=server.CONTRACTOR_UPLOADER_NAME)

    result = asyncio.run(run())
    check("no error", "error" not in result, result)
    saved = fake.tables["pyq"][0] if fake.tables["pyq"] else None
    check("question cleaned", saved and saved["question"] == "A clean stem", saved)
    check("option_a cleaned", saved and saved["option_a"] == "$$Internal energy$$", saved)


def test_pyq_search_warning_flags_a_row_with_a_leftover_artifact():
    print("\n# _pyq_basic_warnings: flags a row that still has a leftover citation/fence (e.g. from before this fix)")
    warnings = server._pyq_basic_warnings(pyq_row(option_a=REAL_OPTION, correct_answer="a", chapter="Thermodynamics"))
    codes = [w["code"] for w in warnings]
    check("ai_artifact warning present", "ai_artifact" in codes, warnings)
    clean_warnings = server._pyq_basic_warnings(pyq_row(correct_answer="a", chapter="Thermodynamics"))
    check("no ai_artifact warning on a clean row", "ai_artifact" not in [w["code"] for w in clean_warnings], clean_warnings)


def main():
    test_real_example_is_cleaned_to_the_intended_value()
    test_citation_mid_sentence_and_multiple_citations()
    test_cite_start_marker_is_cleaned()
    test_code_fence_alone_is_cleaned()
    test_clean_text_is_never_touched()
    test_empty_and_none_are_safe()
    test_every_vision_prompt_now_warns_against_citations_and_fences()
    test_bulk_create_strips_leaked_artifacts_from_question_and_options()
    test_contractor_pyq_fix_strips_leaked_artifacts()
    test_mock_question_add_strips_leaked_artifacts()
    test_pyq_search_warning_flags_a_row_with_a_leftover_artifact()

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
