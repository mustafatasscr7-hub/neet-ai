"""Guards the removal of mockresults.html's legacy client-graded insert: mock_results must only
ever be written by the server (POST /mock-tests/attempts/{id}/submit, using the service key),
never by the browser with the anon key -- a client-side insert/upsert there let a logged-in user
fabricate their own score/history row with one devtools sessionStorage edit. Reading mock_results
from the browser (scoreboard.html's own-history view) is fine and untouched by this check.

Run with: python test_no_client_mock_results_write.py
"""
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
EXTS = (".html", ".js")
EXCLUDE_DIRS = {"node_modules", ".git", "test-fixtures"}

# .insert(/.upsert( after .from('mock_results') or .from("mock_results"), allowing for a little
# whitespace/formatting between the two calls (as a chained Supabase client call would have).
WRITE_RE = re.compile(r"""\.from\(\s*['"]mock_results['"]\s*\)\s*\.\s*(insert|upsert)\s*\(""")


def find_hits():
    hits = []
    for ext in EXTS:
        for path in glob.glob(os.path.join(ROOT, "**", "*" + ext), recursive=True):
            rel = os.path.relpath(path, ROOT)
            if any(part in EXCLUDE_DIRS for part in rel.split(os.sep)):
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    text = f.read()
            except UnicodeDecodeError:
                continue
            for m in WRITE_RE.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                hits.append((rel, line_no, m.group()))
    return hits


def test_no_client_side_mock_results_write():
    hits = find_hits()
    assert not hits, "client-side write(s) to mock_results found: " + ", ".join(f"{rel}:{line}" for rel, line, _ in hits)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    hits = find_hits()
    if hits:
        print(f"FAIL: {len(hits)} client-side write(s) to mock_results found:")
        for rel, line_no, snippet in hits:
            print(f"  {rel}:{line_no}  {snippet}")
        sys.exit(1)
    print(f"PASS: no client-side .from('mock_results').insert/.upsert found in any .html/.js file under {ROOT}")
