"""Regression test for server.py's multi-worker uvicorn.run() call: timeout_worker_healthcheck
must stay well above the worst-case cold `import server` time (measured ~31s before the
2026-12-31 cold-startup-time fix, ~6-7s median after -- see that fix's own report for the
import-time breakdown). uvicorn's own default is 5s, which already failed this by a wide margin
even after the fix's improvement, so this is pinned explicitly rather than left to drift back
down to the default by a future edit that touches this uvicorn.run() call for an unrelated
reason.

Reads server.py's own SOURCE TEXT rather than importing the module and inspecting a live Config/
Process object -- the workers>1 branch calls uvicorn.run(), which would actually start a real
server if executed, and there is no clean way to introspect the value handed to it without doing
that. A source-text check is also what this exact value needs: "will the NEXT person who edits
this call site see a sane default if they don't rethink it" is a textual property, not a runtime
one.

Run with: python test_worker_healthcheck_timeout.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_PY_PATH = os.path.join(HERE, "server.py")

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


import pytest
from conftest import assert_no_new_check_failures


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


def test_timeout_worker_healthcheck_is_60_on_the_multi_worker_run_call():
    print("\n# uvicorn.run()'s workers>1 call pins timeout_worker_healthcheck=60")
    with open(SERVER_PY_PATH, "r", encoding="utf-8") as f:
        source = f.read()

    m = re.search(r'uvicorn\.run\("server:app".*?\)', source, re.DOTALL)
    check("found the multi-worker uvicorn.run(\"server:app\", ...) call", m is not None)
    if not m:
        return
    call_text = m.group(0)

    check("workers=workers is passed (this is the multi-worker call, not a single-worker one)",
          "workers=workers" in call_text, call_text)
    check("timeout_worker_healthcheck=60 (raised from the old 30, well above the old ~31s cold-import worst case)",
          "timeout_worker_healthcheck=60" in call_text, call_text)
    check("the old value of 30 is gone from this call (not left alongside a duplicate/typo)",
          "timeout_worker_healthcheck=30" not in call_text, call_text)
    # graceful shutdown is a different, unrelated timeout on the same call -- confirms the regex
    # above is really anchored on the right call site, not some other uvicorn.run elsewhere.
    # Raised separately (2026-12-31) from 25 to 130 -- a media /chat answer can legitimately run
    # up to 120s on its own, so a deploy's graceful-shutdown window has to be well above that.
    check("timeout_graceful_shutdown=130 (raised from the old 25, above the 120s media-answer cap)",
          "timeout_graceful_shutdown=130" in call_text, call_text)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_timeout_worker_healthcheck_is_60_on_the_multi_worker_run_call()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
