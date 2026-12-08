"""One-off repair for mock-exam rows whose question/option text carries a literal "sqrt" leak
(e.g. "sqrt(2)") instead of a real radical -- process_mock_exam_vision._normalize_sqrt_leak now
fixes this at the source for every NEW vision-read question (see that function's own docstring);
this script backfills the rows already written before that fix existed. Fixes only source='mock'
rows, and reuses _normalize_sqrt_leak itself rather than reimplementing its regex.

    python fix_mock_sqrt_leak.py           # dry run: prints row ids/positions/count only, never text
    python fix_mock_sqrt_leak.py --apply   # re-reads each matched row's own text, normalizes, PATCHes it back

Dry run never selects a text column at all (server-side ilike filter only) -- only --apply ever
reads question/option text into memory, and only long enough to normalize and PATCH it back;
neither mode ever prints that text.
"""
import argparse

import httpx

import server
from process_mock_exam_vision import _normalize_sqrt_leak

URL = server.SUPABASE_URL
HEADERS = {"apikey": server.SUPABASE_SERVICE_KEY, "Authorization": f"Bearer {server.SUPABASE_SERVICE_KEY}"}
TEXT_FIELDS = ("question", "option_a", "option_b", "option_c", "option_d")


def find_matches(client):
    """source='mock' rows where any text field contains the literal word "sqrt" -- select is
    id/mock_name/mock_position only, the text fields themselves are never fetched here."""
    or_clause = "(" + ",".join(f"{f}.ilike.*sqrt*" for f in TEXT_FIELDS) + ")"
    resp = client.get(f"{URL}/rest/v1/pyq", headers=HEADERS, params={
        "source": "eq.mock", "or": or_clause,
        "select": "id,mock_name,mock_position", "order": "mock_name,mock_position",
    })
    resp.raise_for_status()
    return resp.json()


def apply_fix(client, row_id):
    """Fetches this one row's own text fields, normalizes whichever contain the leak, PATCHes
    only those back. Returns True if anything was changed."""
    resp = client.get(f"{URL}/rest/v1/pyq", headers=HEADERS,
                       params={"id": f"eq.{row_id}", "select": ",".join(TEXT_FIELDS)})
    resp.raise_for_status()
    row = resp.json()[0]
    patch = {}
    for field in TEXT_FIELDS:
        value = row.get(field)
        if value and "sqrt" in value.lower():
            patch[field] = _normalize_sqrt_leak(value)
    if not patch:
        return False
    resp = client.patch(f"{URL}/rest/v1/pyq", headers=HEADERS, params={"id": f"eq.{row_id}"}, json=patch)
    resp.raise_for_status()
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the fix (default: dry run)")
    args = parser.parse_args()

    with httpx.Client(timeout=30) as client:
        rows = find_matches(client)
        print(f"{len(rows)} mock row(s) with a 'sqrt' text leak:")
        for r in rows:
            print(f"  {r.get('mock_name')} position {r.get('mock_position')} (id {r['id']})")

        if not args.apply:
            print("\nDry run only -- changed nothing. Re-run with --apply to fix these rows.")
            return

        fixed = 0
        for r in rows:
            if apply_fix(client, r["id"]):
                fixed += 1
        print(f"\nFixed {fixed}/{len(rows)} row(s).")


if __name__ == "__main__":
    main()
