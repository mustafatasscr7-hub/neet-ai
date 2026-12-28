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


# ---------------------------------------------------------------- token-age / pro-plan gates
#
# Added after the Dec 28 2026 Stage 1 run came back invalid: every test account's Supabase
# session token (1-hour lifetime) had expired mid-setup-to-run gap, so every student silently
# fell back to the free/guest path and the run measured the 402 path instead of pro concurrency.
# These two pure helpers back run's per-stage auto-refresh and pro-plan gate -- tested offline,
# no network, same style as the rest of this file.

from datetime import datetime, timedelta, timezone


def test_oldest_token_age_seconds_picks_the_stalest_user():
    now = datetime.now(timezone.utc)
    users = [
        {"signed_in_at": (now - timedelta(minutes=5)).isoformat()},
        {"signed_in_at": (now - timedelta(minutes=45)).isoformat()},
    ]
    age = lt._oldest_token_age_seconds(users, now=now)
    assert 44 * 60 < age < 46 * 60


def test_oldest_token_age_seconds_is_infinite_when_a_user_has_no_timestamp():
    users = [{"signed_in_at": datetime.now(timezone.utc).isoformat()}, {"id": "no-timestamp"}]
    assert lt._oldest_token_age_seconds(users) == float("inf")


def test_non_pro_fraction_empty_pool_is_zero():
    assert lt._non_pro_fraction([], {}) == (0.0, 0, 0)


def test_non_pro_fraction_counts_missing_and_non_pro_plans_the_same_way():
    pool = [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}]
    # "a" is pro, "b" is explicitly free, "c" is missing from the plan map entirely (e.g. the
    # Supabase query for it failed) -- both "b" and "c" must count as non-pro.
    plan_by_id = {"a": "pro", "b": "free"}
    pct, non_pro_count, pool_size = lt._non_pro_fraction(pool, plan_by_id)
    assert non_pro_count == 3
    assert pool_size == 4
    assert pct == 75.0


def test_select_pool_exact_count_uses_one_account_per_student():
    users = [{"id": str(i)} for i in range(5)]
    pool = lt.select_pool(users, 5)
    assert [u["id"] for u in pool] == ["0", "1", "2", "3", "4"]


def test_select_pool_reuses_accounts_when_short(capsys):
    users = [{"id": str(i)} for i in range(2)]
    pool = lt.select_pool(users, 5)
    assert [u["id"] for u in pool] == ["0", "1", "0", "1", "0"]
    assert "reusing accounts" in capsys.readouterr().err


# ---------------------------------------------------------------- pick_question / off-topic ratio

def test_pick_question_zero_ratio_always_on_topic():
    for _ in range(200):
        assert lt.pick_question(0.0) in lt.QUESTIONS


def test_pick_question_full_ratio_always_off_topic():
    for _ in range(200):
        assert lt.pick_question(1.0) in lt.OFFTOPIC_QUESTIONS


def test_pick_question_default_ratio_is_mostly_on_topic_but_sometimes_off_topic():
    # Matches server.py's own FAKE_EMBEDDINGS off-topic classifier (_is_off_topic_pyq_query) --
    # every OFFTOPIC_QUESTIONS entry must actually be recognized as off-topic by it, or the
    # skip-gate this whole split exists to exercise would never fire for them on staging.
    picks = [lt.pick_question(0.15) for _ in range(2000)]
    off_topic_share = sum(1 for p in picks if p in lt.OFFTOPIC_QUESTIONS) / len(picks)
    assert 0.08 < off_topic_share < 0.25  # ~15% with sampling slack, not 0% or 100%


def test_offtopic_questions_contain_no_on_topic_text():
    assert set(lt.OFFTOPIC_QUESTIONS).isdisjoint(set(lt.QUESTIONS))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
