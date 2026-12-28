"""loadtest.py's own safety gates: the target-host allowlist and the /health/ready preflight
check that refuses to run unless the target reports it is staging and in fake-AI mode.

Loaded by explicit file path (not `import loadtest`) so this never collides with the sibling
`loadtest/` directory's own name under pytest's import machinery.

Run with: pytest loadtest/test_safety_checks.py
Fully offline -- preflight_check() is tested against a fake client object (duck-typed: it only
needs an async .get()), never a real httpx.AsyncClient.
"""
import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parent / "loadtest.py"
_spec = importlib.util.spec_from_file_location("loadtest_script", _SCRIPT_PATH)
lt = importlib.util.module_from_spec(_spec)
sys.modules["loadtest_script"] = lt
_spec.loader.exec_module(lt)


# ---------------------------------------------------------------- validate_target

def test_validate_target_accepts_the_one_allowed_staging_host():
    assert lt.validate_target("https://neet-ai-staging-production.up.railway.app") == \
        "https://neet-ai-staging-production.up.railway.app"
    # Trailing slash tolerated.
    assert lt.validate_target("https://neet-ai-staging-production.up.railway.app/") == \
        "https://neet-ai-staging-production.up.railway.app"


@pytest.mark.parametrize("bad_url", [
    "https://api.neet-ai.com",
    "https://neet-ai-production.up.railway.app",
    "https://neet-ai.com",
    "http://neet-ai-staging-production.up.railway.app",  # wrong scheme
    "https://evil.com/neet-ai-staging-production.up.railway.app",
    "https://neet-ai-staging-production.up.railway.app.evil.com",
    "",
    "not-a-url",
])
def test_validate_target_refuses_everything_else(bad_url):
    with pytest.raises(SystemExit):
        lt.validate_target(bad_url)


# ---------------------------------------------------------------- preflight_check

class FakeResponse:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeClient:
    def __init__(self, body):
        self._body = body

    async def get(self, *a, **k):
        return FakeResponse(self._body)


def _run_preflight(body):
    client = FakeClient(body)
    asyncio.run(lt.preflight_check(client, lt.DEFAULT_TARGET))


def test_preflight_passes_when_staging_and_fake_ai_true():
    _run_preflight({"status": "ok", "env": "staging", "fake_ai": True, "fake_embeddings": False})  # must not raise


@pytest.mark.parametrize("body", [
    {"status": "ok", "env": "production", "fake_ai": True},
    {"status": "ok", "env": "production"},  # production's real shape: no fake_ai field at all
])
def test_preflight_refuses_non_staging_env(body):
    with pytest.raises(SystemExit):
        _run_preflight(body)


@pytest.mark.parametrize("body", [
    {"status": "ok", "env": "staging", "fake_ai": False},
    {"status": "ok", "env": "staging"},  # fake_ai missing entirely
    {"status": "ok", "env": "staging", "fake_ai": "true"},  # truthy string, not the real `True`
])
def test_preflight_refuses_when_fake_ai_not_true(body):
    with pytest.raises(SystemExit):
        _run_preflight(body)


def test_preflight_refuses_on_unreachable_or_unparseable_target():
    class BrokenClient:
        async def get(self, *a, **k):
            raise ConnectionError("no route to host")

    with pytest.raises(SystemExit):
        asyncio.run(lt.preflight_check(BrokenClient(), lt.DEFAULT_TARGET))


# ---------------------------------------------------------------- require_staging_supabase_url

def test_require_staging_supabase_url_rejects_wrong_project(monkeypatch):
    monkeypatch.setenv("STAGING_SUPABASE_URL", "https://some-other-project.supabase.co")
    with pytest.raises(SystemExit):
        lt.require_staging_supabase_url()


def test_require_staging_supabase_url_accepts_the_staging_project(monkeypatch):
    url = f"https://{lt.STAGING_SUPABASE_PROJECT_REF}.supabase.co"
    monkeypatch.setenv("STAGING_SUPABASE_URL", url)
    assert lt.require_staging_supabase_url() == url


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
