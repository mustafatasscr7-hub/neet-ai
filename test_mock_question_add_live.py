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

        # ---- chapter passthrough against the real schema (unsaved-card Chapter field) ----
        # Deleted right away (not left for the final cleanup pass), same reasoning as the
        # concurrent-add race probe below -- the later position-count checks in this test assume
        # an exact row count under this mock_name, and this row must not throw that off.
        r = await server.admin_mock_question_add(add_request(server, mock_position=8, chapter="Human Reproduction"), _=None)
        check("add with a chapter succeeds against the real schema", "created" in r, r)
        if "created" in r:
            check("chapter is stored as given", r["created"].get("chapter") == "Human Reproduction", r["created"])
            await server.async_client.delete(
                f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
                params={"id": f"eq.{r['created']['id']}"},
            )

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

        # ---- concurrent add at the same free position (TOCTOU race) ----
        # Confirmed live before the fix: two concurrent requests for the same free position could
        # both pass the occupied-position check and both insert, leaving two rows at the same
        # mock_position. _get_mock_add_lock (server.py) now serializes the check+insert per
        # mock_name, so only one of two truly concurrent adds at the same position can win.
        race_results = await asyncio.gather(
            server.admin_mock_question_add(add_request(server, mock_position=7), _=None),
            server.admin_mock_question_add(add_request(server, mock_position=7), _=None),
        )
        race_successes = [r for r in race_results if "created" in r]
        race_errors = [r for r in race_results if "error" in r]
        check("exactly one of two concurrent adds at the same position succeeds, the other gets the plain occupied-position error",
              len(race_successes) == 1 and len(race_errors) == 1, race_results)
        # Removed right away (not left for the final cleanup pass) so the row count the later
        # position-4 data-loss check expects isn't thrown off by this race probe.
        for r in race_successes:
            await server.async_client.delete(
                f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
                params={"id": f"eq.{r['created']['id']}"},
            )

        # ---- data-loss check: adding a question must never touch any existing row ----
        # Fills positions 5 and 6 (4 stays open, deliberately), snapshots every field an admin
        # would notice if it changed, adds a question at 4 through the same function the page's
        # endpoint calls, then re-fetches and diffs. This is the live-DB check for the bug report
        # that "Add question above/below" made a neighbouring row disappear -- confirms the row
        # itself was always intact (the disappearance was a front-end rendering bug, fixed in
        # admin-pyq-preview.html/contractor-pdf-review.html's insertAddedMockQuestion/
        # insertAddedFixRow), and guards against any future change to the insert path (an
        # on_conflict/upsert, a position-shift, a unique-index side effect) actually touching data.
        for extra_pos, qnum in ((5, 50), (6, 60)):
            r = await server.admin_mock_question_add(add_request(server, mock_position=extra_pos, correct_answer="C"), _=None)
            check(f"seed add at position {extra_pos} succeeds", "created" in r, r)
            if "created" in r:
                created_ids.append(r["created"]["id"])

        def snapshot(rows):
            return {
                row["id"]: (row.get("mock_position"), row.get("question"), row.get("option_a"),
                            row.get("option_b"), row.get("option_c"), row.get("option_d"),
                            row.get("review_status"), row.get("correct_answer"), row.get("diagram_url"))
                for row in rows
            }

        before_rows = await server._pyq_mock_rows(MOCK_NAME)
        before = snapshot(before_rows)
        check("5 rows present before the position-4 add", len(before) == 5, sorted(before))

        r4 = await server.admin_mock_question_add(add_request(server, mock_position=4, correct_answer="D"), _=None)
        check("add at position 4 succeeds", "created" in r4, r4)
        if "created" in r4:
            created_ids.append(r4["created"]["id"])

        after_rows = await server._pyq_mock_rows(MOCK_NAME)
        after = snapshot(after_rows)
        check("exactly one new row after the position-4 add", len(after) == len(before) + 1, sorted(after))
        unchanged = all(id_ in after and after[id_] == snap for id_, snap in before.items())
        check("all 5 pre-existing rows are byte-for-byte unchanged (no update/replace/move/delete)",
              unchanged, "a pre-existing row was altered or removed by the add")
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
