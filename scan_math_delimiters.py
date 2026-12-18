"""Scan the pyq table (regular PYQs and fixed mock exams alike) for rows whose question/option
text has a scan-mangled $/$$ math wrapper -- the same rule server.py now applies at save time
(pipeline Save, contractor fix-and-resubmit, admin resubmit) and math-format.js applies in every
page's live preview, repair_math_delimiters/repairMathDelimiters.

Run with: python scan_math_delimiters.py            (report only -- reads, never writes)
          python scan_math_delimiters.py --apply    (repair the flagged rows in place)

Reports counts only -- by row id (and mock_position, for a mock-exam row) -- never question
text. --apply re-checks has_unbalanced_math right before writing each row (in case something
else touched it between the scan and the write) and PATCHes only the fields that actually
changed.
"""
import argparse
import asyncio
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx

import server
from question_math_repair import has_unbalanced_math, repair_math_delimiters

# Normally created by server.py's FastAPI lifespan, which doesn't run for a standalone script.
server.async_client = httpx.AsyncClient()

H = {"apikey": server.SUPABASE_SERVICE_KEY, "Authorization": f"Bearer {server.SUPABASE_SERVICE_KEY}"}
URL = server.SUPABASE_URL
TEXT_FIELDS = ("question", "option_a", "option_b", "option_c", "option_d")
SELECT = "id,mock_name,mock_position,source," + ",".join(TEXT_FIELDS)


async def fetch_all() -> list:
    rows, offset = [], 0
    while True:
        resp = await server.async_client.get(
            f"{URL}/rest/v1/pyq", headers={**H, "Range": f"{offset}-{offset + 999}"},
            params={"select": SELECT}, timeout=120
        )
        batch = resp.json()
        if not isinstance(batch, list):
            raise RuntimeError(f"pyq fetch failed: {batch}")
        rows += batch
        if len(batch) < 1000:
            return rows
        offset += 1000


def row_label(row: dict) -> str:
    if row.get("source") == "mock" and row.get("mock_position") is not None:
        return f"id={row['id']} mock={row.get('mock_name')!r} position={row['mock_position']}"
    return f"id={row['id']}"


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    rows = await fetch_all()
    print(f"scanned {len(rows)} pyq rows")

    flagged = []
    for row in rows:
        bad_fields = [f for f in TEXT_FIELDS if has_unbalanced_math(row.get(f) or "")]
        if bad_fields:
            flagged.append((row, bad_fields))

    print(f"flagged {len(flagged)} rows with an unbalanced $/$$ wrapper")
    for row, bad_fields in flagged:
        print(f"  {row_label(row)} fields={len(bad_fields)}")

    if not args.apply:
        print("dry run only -- rerun with --apply to fix these rows")
        return

    fixed, skipped = 0, 0
    for row, bad_fields in flagged:
        update = {}
        for f in bad_fields:
            current = row.get(f) or ""
            if not has_unbalanced_math(current):
                continue  # changed since the scan above; leave it alone
            update[f] = repair_math_delimiters(current)
        if not update:
            skipped += 1
            continue
        resp = await server.async_client.patch(
            f"{URL}/rest/v1/pyq",
            headers={**H, "Content-Type": "application/json", "Prefer": "return=minimal"},
            params={"id": f"eq.{row['id']}"},
            json=update,
        )
        if resp.status_code >= 400:
            print(f"  FAILED {row_label(row)}: {resp.status_code}")
            skipped += 1
        else:
            fixed += 1
    print(f"applied: fixed {fixed}, skipped {skipped}")


if __name__ == "__main__":
    asyncio.run(main())
