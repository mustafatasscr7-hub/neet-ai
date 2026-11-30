"""Regression test for "Add question above/below" (mock-question-add.js + admin-pyq-preview.html
+ contractor-pdf-review.html's Needs fix queue) against the REAL Supabase schema -- a companion to
test_mock_question_add.py's FakeSupabase version, not a replacement for it. A fake PostgREST stand-
in can never enforce a real NOT NULL column, CHECK constraint or unique index the same way the
live table does, and that was one of the live candidates for why Save might look like it does
nothing; this hits the real pyq table through the real endpoint functions, using one throwaway
mock_name, and deletes every row it creates afterward (verified, not assumed).

Run with: .venv/Scripts/python.exe test_mock_question_add_live.py
Needs the real SUPABASE_URL/SUPABASE_SERVICE_KEY in the environment (.env) -- prints SKIPPED and
exits 0 if they're not set, so this never breaks a run in an environment with no real credentials.
Makes no model call, logs no question text or secrets.
"""
import asyncio
import io
import os
import sys
import uuid

import httpx

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


# Tagged so it's unmistakable as test data if cleanup here is ever interrupted, and distinct per
# run so a previous run's leftover rows can never collide with this run's positions.
MOCK_NAME = f"ZZ AUTOTEST mock-question-add ({uuid.uuid4().hex[:8]}, safe to delete)"


async def _noop_embed(*args, **kwargs):
    pass


def add_request(server, **over):
    base = dict(
        mock_name=MOCK_NAME, mock_position=1, question="Automated test question -- not real content",
        option_a="A", option_b="B", option_c="C", option_d="D", correct_answer="B",
    )
    base.update(over)
    return server.MockQuestionAddRequest(**base)


async def cleanup(server, created_ids):
    if created_ids:
        resp = await server.async_client.delete(
            f"{server.SUPABASE_URL}/rest/v1/pyq",
            headers=server.ADMIN_HEADERS,
            params={"id": f"in.({','.join(created_ids)})"},
        )
        print(f"cleanup: deleted {len(created_ids)} test row(s), status {resp.status_code}")
    leftover = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{MOCK_NAME}", "select": "id"},
    )
    check("no test rows left behind under this run's mock_name after cleanup", leftover.json() == [], leftover.text)


async def main():
    import server  # its own load_dotenv() populates SUPABASE_URL/SUPABASE_SERVICE_KEY from .env

    if not (server.SUPABASE_URL and server.SUPABASE_SERVICE_KEY):
        print("SKIPPED: SUPABASE_URL/SUPABASE_SERVICE_KEY not set -- this test needs the real project.")
        return True

    # server.async_client is only ever created in the app's lifespan (uvicorn startup), which also
    # warms up the OpenAI/DeepSeek clients -- none of that is needed here, so a plain real
    # httpx.AsyncClient is enough to drive the real Supabase REST calls this feature actually makes.
    server.async_client = httpx.AsyncClient()
    # Each add schedules a fire-and-forget background embedding call (asyncio.create_task) that
    # outlives this function -- not what this test is checking, and a real OpenAI call per row
    # besides. Same no-op swap test_mock_question_add.py's offline version already uses.
    server._embed_pyq_row_background = _noop_embed

    created_ids = []
    try:
        # ---- admin add at a free position, against the real table ----
        r = await server.admin_mock_question_add(add_request(server, mock_position=1), _=None)
        check("admin add succeeds against the real schema", "created" in r, r)
        if "created" in r:
            created_ids.append(r["created"]["id"])
            check("row is source='mock', review_status='pending'",
                  r["created"].get("source") == "mock" and r["created"].get("review_status") == "pending", r["created"])

        # ---- admin add with an image (diagram_url) ----
        r = await server.admin_mock_question_add(
            add_request(server, mock_position=2, diagram_url="https://example.com/zz-autotest-diagram.png"), _=None)
        check("admin add with an image succeeds against the real schema", "created" in r, r)
        if "created" in r:
            created_ids.append(r["created"]["id"])
            check("has_diagram is set when diagram_url is given",
                  r["created"].get("has_diagram") is True and bool(r["created"].get("diagram_url")), r["created"])

        # ---- contractor add at a free position ----
        r = await server.contractor_mock_question_add(add_request(server, mock_position=3), _=None)
        check("contractor add succeeds against the real schema", "created" in r, r)
        if "created" in r:
            created_ids.append(r["created"]["id"])
            check("contractor row is attributed correctly",
                  r["created"].get("uploaded_by") == "contractor"
                  and r["created"].get("uploader_name") == server.CONTRACTOR_UPLOADER_NAME, r["created"])

        # ---- occupied position: clean plain-string error, nothing extra created ----
        r = await server.admin_mock_question_add(add_request(server, mock_position=1), _=None)
        check("occupied position is rejected with a plain-string error, not an object",
              "error" in r and isinstance(r["error"], str) and bool(r["error"]) and "created" not in r, r)

        # ---- the read-only positions endpoint agrees with what was actually written ----
        pos = await server.admin_mock_question_positions(mock_name=MOCK_NAME, _=None)
        check("positions_used reflects exactly the three real rows written above",
              set(pos.get("positions_used", [])) == {1, 2, 3}, pos)
    finally:
        await cleanup(server, created_ids)
        await server.async_client.aclose()

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = asyncio.run(main())
    sys.exit(0 if ok else 1)
