"""Shared pytest setup for the whole test_*.py suite.

Every test file already mocks Supabase itself (httpx.MockTransport, see each file's own
FakeSupabase/handle()) and never needs a real key for its own test logic -- the only reason
importing server.py used to require a real .env at all is that it builds its provider clients
(openai.AsyncOpenAI, etc.) and calls load_dotenv() at module load time, and those constructors
raise on a missing/empty key.

Plain assignment (not os.environ.setdefault), so these dummy values always win over a real local
.env, even if one happens to exist on this machine: the suite must never run against production
credentials, and must never need them to simply import server.py. conftest.py runs before pytest
imports any test module, so this is in place before server.py's own load_dotenv() call (which
defaults to override=False, so it leaves an already-set variable alone) ever runs.
"""
import os

os.environ["OPENAI_KEY"] = "test-dummy-key"  # pragma: allowlist secret
os.environ["QWEN_API_KEY"] = "test-dummy-key"  # pragma: allowlist secret
os.environ["GEMINI_API_KEY"] = "test-dummy-key"  # pragma: allowlist secret
os.environ["DEEPSEEK_KEY"] = "test-dummy-key"  # pragma: allowlist secret
os.environ["SUPABASE_URL"] = "https://test-dummy.supabase.co"
os.environ["SUPABASE_KEY"] = "test-dummy-anon-key"  # pragma: allowlist secret
# Deliberately a DIFFERENT dummy string from SUPABASE_KEY above: server.py's /account/delete
# refuses to run at all when SUPABASE_SERVICE_KEY == SUPABASE_KEY (its own fallback for an
# unset service key, there specifically to avoid a half-deleted account under RLS) -- a real
# local .env already has two distinct keys, so this only needs matching here.
os.environ["SUPABASE_SERVICE_KEY"] = "test-dummy-service-key"  # pragma: allowlist secret
os.environ["ADMIN_PASSWORD"] = "test-dummy-admin-password"  # pragma: allowlist secret

import pytest


def assert_no_new_check_failures(failed_list, before_count):
    """Each test_*.py file's own check(label, condition, ...) helper never raises -- it only
    appends to that file's module-level _failed list and prints "FAIL: ...", so python
    test_X.py's __main__ can run every check in a test and report a full summary at the end
    instead of stopping at the first miss. Plain pytest has no way to see that -- call this from
    a fixture's teardown (after capturing before_count = len(_failed) at setup time) so a real
    check() failure still fails the pytest test, instead of silently reporting it as passed."""
    new = failed_list[before_count:]
    if new:
        pytest.fail(f"{len(new)} check() failure(s): {new}")
