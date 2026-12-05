"""Regression test for the "Remove doesn't delete the database row" bug (admin-pdf-review.html /
contractor-pdf-review.html's blocks[] Remove button, and the new /contractor/pyq-delete endpoint),
against the REAL Supabase schema. Mirrors test_mock_question_add_live.py's style: calls the
endpoint coroutines directly, one throwaway mock_name, deletes every row it creates afterward
(verified, not assumed).

Run with: .venv/Scripts/python.exe test_mock_remove_delete.py
Needs the real SUPABASE_URL/SUPABASE_SERVICE_KEY in the environment (.env) -- prints SKIPPED and
exits 0 if they're not set. Makes no model call, logs no question text or secrets.
"""
import asyncio
import io
import os
import sys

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


# Named exactly as the user specified, not uuid-suffixed -- wiped at both start and end so a
# stale leftover from an interrupted previous run can never cause a false position-occupied
# failure here.
MOCK_NAME = "ZZ Test Remove"


async def _noop_embed(*args, **kwargs):
    pass


def add_request(server, **over):
    base = dict(
        mock_name=MOCK_NAME, mock_position=1, question="Automated test question -- not real content",
        option_a="A", option_b="B", option_c="C", option_d="D", correct_answer="B",
    )
    base.update(over)
    return server.MockQuestionAddRequest(**base)


async def wipe_mock(server):
    resp = await server.async_client.delete(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{MOCK_NAME}"},
    )
    return resp


async def row_count(server):
    resp = await server.async_client.get(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"mock_name": f"eq.{MOCK_NAME}", "select": "id"},
    )
    resp.raise_for_status()
    return resp.json()


async def set_approved(server, pyq_id):
    resp = await server.async_client.patch(
        f"{server.SUPABASE_URL}/rest/v1/pyq", headers=server.ADMIN_HEADERS,
        params={"id": f"eq.{pyq_id}"}, json={"review_status": "approved"},
    )
    resp.raise_for_status()


def check_no_fetch_in_source(label, file_path, func_name):
    with open(file_path, "r", encoding="utf-8") as f:
        text = f.read()
    start = text.find(f"function {func_name}(")
    if start == -1:
        check(label, False, f"{func_name} not found in {file_path}")
        return
    # Up to the next top-level function definition, a generous slice this short function body
    # never reaches -- good enough to prove the absence of a fetch( call inside it.
    body = text[start:start + 600]
    check(label, "fetch(" not in body, "found a fetch( call inside " + func_name)


async def main():
    import server  # its own load_dotenv() populates SUPABASE_URL/SUPABASE_SERVICE_KEY from .env

    if not (server.SUPABASE_URL and server.SUPABASE_SERVICE_KEY):
        print("SKIPPED: SUPABASE_URL/SUPABASE_SERVICE_KEY not set -- this test needs the real project.")
        return True

    server.async_client = httpx.AsyncClient()
    server._embed_pyq_row_background = _noop_embed

    # ---- client-only sanity check: unsaved-card Remove must never touch the network ----
    here = os.path.dirname(os.path.abspath(__file__))
    check_no_fetch_in_source(
        "removeUnsavedCard (admin-pyq-preview.html) makes no network call",
        os.path.join(here, "admin-pyq-preview.html"), "removeUnsavedCard",
    )
    check_no_fetch_in_source(
        "removeUnsavedFixCard (contractor-pdf-review.html) makes no network call",
        os.path.join(here, "contractor-pdf-review.html"), "removeUnsavedFixCard",
    )

    await wipe_mock(server)
    try:
        # ---- add 3 real rows, then delete all 3 via the admin endpoint ----
        created_ids = []
        for pos in (1, 2, 3):
            r = await server.admin_mock_question_add(add_request(server, mock_position=pos), _=None)
            check(f"seed add at position {pos} succeeds", "created" in r, r)
            if "created" in r:
                created_ids.append(r["created"]["id"])
        check("3 rows present after seeding", len(await row_count(server)) == 3, "")

        for pid in created_ids:
            r = await server.admin_pyq_delete(pid, _=None)
            check(f"admin delete of {pid} succeeds", r.get("success") is True, r)
        check("0 rows left after deleting all 3", len(await row_count(server)) == 0, "")

        pos_after = await server.admin_mock_question_positions(mock_name=MOCK_NAME, _=None)
        check("positions_used is empty after the 3 deletes",
              pos_after.get("positions_used") == [], pos_after)

        # ---- a contractor cannot delete a row they didn't add themselves ----
        r = await server.admin_mock_question_add(add_request(server, mock_position=10), _=None)
        check("admin seed add succeeds", "created" in r, r)
        admin_row_id = r["created"]["id"]
        check("admin-added row is not uploaded_by='contractor'",
              r["created"].get("uploaded_by") != "contractor", r["created"])

        r = await server.contractor_pyq_delete(admin_row_id, _=None)
        check("contractor cannot delete an admin-added row",
              "error" in r and isinstance(r["error"], str) and "yourself" in r["error"], r)
        remaining = await row_count(server)
        check("the admin-added row still exists after the rejected contractor delete",
              any(row["id"] == admin_row_id for row in remaining), remaining)

        # ---- a contractor cannot delete their own row once it's approved ----
        r = await server.contractor_mock_question_add(add_request(server, mock_position=11), _=None)
        check("contractor seed add succeeds", "created" in r, r)
        contractor_row_id = r["created"]["id"]
        check("contractor-added row is uploaded_by='contractor'",
              r["created"].get("uploaded_by") == "contractor", r["created"])
        await set_approved(server, contractor_row_id)

        r = await server.contractor_pyq_delete(contractor_row_id, _=None)
        check("contractor cannot delete their own already-approved row",
              "error" in r and isinstance(r["error"], str) and "approved" in r["error"], r)
        remaining = await row_count(server)
        check("the approved row still exists after the rejected contractor delete",
              any(row["id"] == contractor_row_id for row in remaining), remaining)

        # ---- a contractor CAN delete their own still-pending row ----
        r = await server.contractor_mock_question_add(add_request(server, mock_position=12), _=None)
        check("second contractor seed add succeeds", "created" in r, r)
        pending_row_id = r["created"]["id"]

        r = await server.contractor_pyq_delete(pending_row_id, _=None)
        check("contractor can delete their own still-pending row", r.get("success") is True, r)
        remaining = await row_count(server)
        check("the pending row is actually gone",
              not any(row["id"] == pending_row_id for row in remaining), remaining)

        # ---- deleting a row that no longer exists is a clean error, not a crash ----
        r = await server.admin_pyq_delete(pending_row_id, _=None)
        check("re-deleting an already-deleted row returns a plain error, not a crash",
              "error" in r and isinstance(r["error"], str), r)
    finally:
        await wipe_mock(server)
        leftover = await row_count(server)
        check("zero residue under this mock_name at the end", leftover == [], leftover)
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
