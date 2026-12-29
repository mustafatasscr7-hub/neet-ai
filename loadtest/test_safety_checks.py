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
import time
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
    def __init__(self, body, status_code=200):
        self._body = body
        self.status_code = status_code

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


# ---------------------------------------------------------------- setup --append

def test_next_loadtest_email_index_empty_list_starts_at_zero():
    assert lt._next_loadtest_email_index([]) == 0


def test_next_loadtest_email_index_continues_after_the_highest_existing_one():
    users = [{"email": "loadtest+0@example.invalid"}, {"email": "loadtest+49@example.invalid"},
              {"email": "loadtest+12@example.invalid"}]
    assert lt._next_loadtest_email_index(users) == 50


def test_next_loadtest_email_index_ignores_non_matching_emails():
    users = [{"email": "loadtest+5@example.invalid"}, {"email": "someone-else@example.com"}, {}]
    assert lt._next_loadtest_email_index(users) == 6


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


# ---------------------------------------------------------------- live stop rules (Stage 2)

def test_watchdog_should_stop_for_errors_waits_for_min_requests():
    assert lt._watchdog_should_stop_for_errors(total_requests=10, bad_requests=5, threshold=0.05, min_requests=20) is False


def test_watchdog_should_stop_for_errors_trips_over_threshold():
    assert lt._watchdog_should_stop_for_errors(total_requests=25, bad_requests=2, threshold=0.05, min_requests=20) is True


def test_watchdog_should_stop_for_errors_stays_quiet_under_threshold():
    assert lt._watchdog_should_stop_for_errors(total_requests=25, bad_requests=1, threshold=0.05, min_requests=20) is False


def test_watchdog_should_stop_for_health_never_trips_while_healthy():
    assert lt._watchdog_should_stop_for_health(health_fail_since=None, now=1000.0, fail_seconds=30.0) is False


def test_watchdog_should_stop_for_health_trips_once_fail_window_elapses():
    assert lt._watchdog_should_stop_for_health(health_fail_since=50.0, now=79.9, fail_seconds=30.0) is False
    assert lt._watchdog_should_stop_for_health(health_fail_since=50.0, now=80.0, fail_seconds=30.0) is True


def test_stage_metrics_bad_count_includes_dropped_and_every_status():
    m = lt.StageMetrics()
    m.record_success(1.0, 2.0)
    m.record_status(402)
    m.record_status(429)
    m.record_dropped()
    assert m.bad_count() == 3  # 402 + 429 + dropped, success excluded
    assert m.requests == 4


class _FakeHealthClient:
    """get() always answers /health/ready; everything else (student_loop's own calls, never
    exercised in these watchdog-only tests) is unused. Once `healthy_sequence` is exhausted it
    keeps repeating its last value -- timing-sensitive tests shouldn't risk an IndexError over an
    extra tick or two of real asyncio scheduling overhead."""
    def __init__(self, healthy_sequence):
        self._sequence = list(healthy_sequence)
        self._i = 0

    async def get(self, url, timeout=None):
        healthy = self._sequence[min(self._i, len(self._sequence) - 1)]
        self._i += 1
        return FakeResponse({}, status_code=200 if healthy else 503)


def test_stage_watchdog_stops_on_sustained_health_failure():
    client = _FakeHealthClient([False, False, False, False])
    state = lt.RunState(max_requests=0)
    metrics = lt.StageMetrics()
    deadline = time.monotonic() + 1.0
    asyncio.run(lt._stage_watchdog(client, "https://staging", state, metrics, deadline,
                                    interval=0.05, health_fail_seconds=0.1, error_rate_threshold=1.0))
    assert state.stop is True
    assert metrics.stopped_reason and "health" in metrics.stopped_reason.lower()


def test_stage_watchdog_stops_on_high_error_rate():
    client = _FakeHealthClient([True, True, True, True, True])
    state = lt.RunState(max_requests=0)
    metrics = lt.StageMetrics()
    for _ in range(25):
        metrics.record_status(500)  # well over any reasonable error-rate threshold
    deadline = time.monotonic() + 1.0
    asyncio.run(lt._stage_watchdog(client, "https://staging", state, metrics, deadline,
                                    interval=0.05, health_fail_seconds=100.0, error_rate_threshold=0.05))
    assert state.stop is True
    assert metrics.stopped_reason and "error rate" in metrics.stopped_reason.lower()


def test_stage_watchdog_leaves_a_healthy_low_error_stage_alone():
    client = _FakeHealthClient([True, True, True])
    state = lt.RunState(max_requests=0)
    metrics = lt.StageMetrics()
    for _ in range(25):
        metrics.record_success(1.0, 2.0)
    deadline = time.monotonic() + 0.2
    asyncio.run(lt._stage_watchdog(client, "https://staging", state, metrics, deadline,
                                    interval=0.05, health_fail_seconds=30.0, error_rate_threshold=0.05))
    assert state.stop is False
    assert metrics.stopped_reason is None


# ---------------------------------------------------------------- seed-ncert / cleanup NCERT rows
#
# Offline only -- no real httpx.AsyncClient anywhere below. _fetch_loadtest_ncert_rows and
# _cleanup_loadtest_ncert_rows both take their client as a plain argument (duck-typed: get/post/
# delete), so they're tested directly against a fake one; cmd_seed_ncert/cmd_cleanup themselves
# are only exercised up to their require_staging_supabase_url() guard, which raises SystemExit
# before either ever constructs a real httpx.AsyncClient or sends a request.

class FakeNcertClient:
    """get() returns `existing_rows` for any ncert_content lookup; post()/delete() never touch a
    network, just record what they were called with."""
    def __init__(self, existing_rows=None):
        self.existing_rows = existing_rows if existing_rows is not None else []
        self.posted_json = None
        self.deleted_params = None

    async def get(self, url, headers=None, params=None):
        return FakeResponse(self.existing_rows)

    async def post(self, url, headers=None, json=None):
        self.posted_json = json
        return FakeResponse([{"id": "fake"}] * len(json), status_code=201)

    async def delete(self, url, headers=None, params=None):
        self.deleted_params = params
        return FakeResponse(None, status_code=204)


def test_loadtest_ncert_rows_all_marked_with_loadtest_and_share_one_embedding():
    rows = lt._loadtest_ncert_rows()
    assert len(rows) == 8
    assert all(r["chapter_name"].startswith("LOADTEST") for r in rows)
    assert len({r["subject"] for r in rows}) == 2
    assert len({r["chapter_name"] for r in rows}) == 8  # every chapter distinct
    # Every row's embedding is bit-for-bit the same vector, on purpose (see
    # _loadtest_embedding_vector's own docstring for why that's what makes retrieval match).
    assert all(r["embedding"] == rows[0]["embedding"] for r in rows)
    assert len(rows[0]["embedding"]) == lt.NCERT_EMBEDDING_DIMS


def test_loadtest_embedding_vector_is_deterministic_across_calls():
    assert lt._loadtest_embedding_vector() == lt._loadtest_embedding_vector()


def test_loadtest_ncert_rows_content_is_placeholder_not_real_book_text():
    for row in lt._loadtest_ncert_rows():
        content = row["content"]
        assert "Loadtest placeholder text" in content
        assert "synthetic filler" in content
        assert "never" in content.lower() and "real" in content.lower()
        # A floor against accidentally pasting real NCERT prose in here later: every row's own
        # chapter_name marker must appear in its own content, so this stays obviously self-
        # describing filler rather than copied book text.
        assert row["chapter_name"] in content


def test_fetch_loadtest_ncert_rows_uses_the_loadtest_marker_pattern():
    client = FakeNcertClient(existing_rows=[{"id": "1", "chapter_name": "LOADTEST Physics Chapter 1"}])
    rows = asyncio.run(lt._fetch_loadtest_ncert_rows(client, "https://staging.supabase.co", {}))
    assert rows == [{"id": "1", "chapter_name": "LOADTEST Physics Chapter 1"}]


def test_seed_ncert_refuses_against_non_staging_supabase_url(monkeypatch):
    monkeypatch.setenv("STAGING_SUPABASE_URL", "https://some-other-project.supabase.co")
    with pytest.raises(SystemExit):
        asyncio.run(lt.cmd_seed_ncert(None))


def test_cleanup_refuses_against_non_staging_supabase_url(monkeypatch):
    monkeypatch.setenv("STAGING_SUPABASE_URL", "https://some-other-project.supabase.co")

    class _Args:
        dry_run = False

    with pytest.raises(SystemExit):
        asyncio.run(lt.cmd_cleanup(_Args()))


def test_cleanup_loadtest_ncert_rows_dry_run_reports_counts_without_deleting():
    client = FakeNcertClient(existing_rows=[{"id": str(i)} for i in range(5)])
    asyncio.run(lt._cleanup_loadtest_ncert_rows(client, "https://staging.supabase.co", {}, dry_run=True))
    assert client.deleted_params is None


def test_cleanup_loadtest_ncert_rows_refuses_over_the_row_cap():
    over_cap = lt.NCERT_CLEANUP_MAX_ROWS + 1
    client = FakeNcertClient(existing_rows=[{"id": str(i)} for i in range(over_cap)])
    with pytest.raises(SystemExit):
        asyncio.run(lt._cleanup_loadtest_ncert_rows(client, "https://staging.supabase.co", {}, dry_run=False))
    assert client.deleted_params is None  # refused before ever attempting the delete


def test_cleanup_loadtest_ncert_rows_deletes_exactly_the_marked_rows_under_the_cap():
    client = FakeNcertClient(existing_rows=[{"id": "1"}, {"id": "2"}])
    asyncio.run(lt._cleanup_loadtest_ncert_rows(client, "https://staging.supabase.co", {}, dry_run=False))
    assert client.deleted_params == {"chapter_name": f"like.{lt.NCERT_LOADTEST_MARKER_PATTERN}"}


def test_cleanup_loadtest_ncert_rows_no_rows_is_a_noop():
    client = FakeNcertClient(existing_rows=[])
    asyncio.run(lt._cleanup_loadtest_ncert_rows(client, "https://staging.supabase.co", {}, dry_run=False))
    assert client.deleted_params is None


# ---------------------------------------------------------------- stale embedding_cache purge

def test_loadtest_question_hashes_cover_every_question_and_only_those():
    import hashlib
    hashes = lt._loadtest_question_hashes()
    all_questions = lt.QUESTIONS + lt.OFFTOPIC_QUESTIONS
    assert len(hashes) == len(set(all_questions))  # one per distinct question, no extras
    for q in all_questions:
        assert lt._question_hash(q) in hashes
    # A question that was never in either pool must not collide with one that was.
    assert lt._question_hash("Some question nobody asked.") not in hashes


def test_purge_loadtest_embedding_cache_targets_exactly_the_loadtest_hashes():
    client = FakeNcertClient()
    asyncio.run(lt._purge_loadtest_embedding_cache(client, "https://staging.supabase.co", {}))
    expected = f"in.({','.join(lt._loadtest_question_hashes())})"
    assert client.deleted_params == {"question_hash": expected}


# ---------------------------------------------------------------- --unique-questions

def test_build_question_text_unchanged_when_off():
    assert lt.build_question_text("Explain how osmosis differs from diffusion.", unique=False) == \
        "Explain how osmosis differs from diffusion."


def test_build_question_text_unique_per_call_when_on():
    texts = {lt.build_question_text("Explain how osmosis differs from diffusion.", unique=True) for _ in range(50)}
    assert len(texts) == 50  # every call produced different text -> a different cache key each time


def test_build_question_text_keeps_the_original_words_intact():
    # The off-topic classifier (_is_off_topic_pyq_query on server.py) matches whole words from
    # OFF_TOPIC_PYQ_TERMS -- the suffix must never obscure or alter any of the question's own
    # words, on-topic or off-topic alike.
    original = "Who's the current prime minister of India?"
    suffixed = lt.build_question_text(original, unique=True)
    assert suffixed.startswith(original)
    assert suffixed != original


def test_build_question_text_suffix_has_no_real_words():
    suffix = lt.build_question_text("x", unique=True)[len("x"):].strip()
    assert suffix.strip("()").isalnum()  # a bare hex token in parens, nothing else


# ---------------------------------------------------------------- _refresh_user_tokens retry patience
#
# Added after a live run against the full 100-account pool showed the original version (flat 12s
# cooldown between rounds, no pacing within a round) giving up too early -- see
# _refresh_user_tokens' own docstring. Supabase's auth endpoint is never actually reached here:
# httpx.AsyncClient is monkeypatched to use httpx.MockTransport, and asyncio.sleep is monkeypatched
# to record its calls instead of actually sleeping, so these run instantly.

import httpx

_RealAsyncClient = httpx.AsyncClient  # captured before any test below patches httpx.AsyncClient --
# a lambda that called httpx.AsyncClient(...) directly would call right back into itself once
# patched (lt.httpx IS the real httpx module, not a copy) and recurse forever.


def _mock_transport_client_factory(handler):
    return lambda **kw: _RealAsyncClient(transport=httpx.MockTransport(handler))


def test_refresh_user_tokens_paces_within_a_round(monkeypatch):
    users = [{"id": f"u{i}", "email": f"loadtest+{i}@example.invalid", "password": "x"} for i in range(5)]
    call_count = {"n": 0}

    def handler(request):
        call_count["n"] += 1
        # Every account 429s on its first attempt, then succeeds on its second.
        if call_count["n"] <= len(users):
            return httpx.Response(429, json={"error": "over_request_rate_limit"})
        return httpx.Response(200, json={"access_token": "new-token"})

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(lt.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(lt.httpx, "AsyncClient", _mock_transport_client_factory(handler))

    refreshed, failed = asyncio.run(lt._refresh_user_tokens(
        users, "https://x.supabase.co", "service-key",
        max_rounds=3, initial_cooldown_seconds=15.0, cooldown_backoff=2.0, pace_seconds=0.5,
    ))

    assert refreshed == len(users)
    assert failed == []
    # pace_seconds was awaited between each sign-in within BOTH rounds (round 1: all 429, still
    # paced; round 2: all succeed, still paced) -- (len(users) - 1) gaps per round, two rounds.
    pace_sleeps = [s for s in sleeps if s == 0.5]
    assert len(pace_sleeps) == 2 * (len(users) - 1)
    # Exactly one between-round cooldown, at the configured initial value.
    cooldown_sleeps = [s for s in sleeps if s != 0.5]
    assert cooldown_sleeps == [15.0]


def test_refresh_user_tokens_cooldown_grows_across_rounds(monkeypatch):
    users = [{"id": "u0", "email": "loadtest+0@example.invalid", "password": "x"}]
    call_count = {"n": 0}

    def handler(request):
        call_count["n"] += 1
        if call_count["n"] <= 3:
            return httpx.Response(429, json={"error": "over_request_rate_limit"})
        return httpx.Response(200, json={"access_token": "tok"})

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(lt.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(lt.httpx, "AsyncClient", _mock_transport_client_factory(handler))

    refreshed, failed = asyncio.run(lt._refresh_user_tokens(
        users, "https://x.supabase.co", "service-key",
        max_rounds=5, initial_cooldown_seconds=15.0, cooldown_backoff=2.0, max_cooldown_seconds=50.0, pace_seconds=0.0,
    ))

    assert refreshed == 1 and failed == []
    # 3 failed rounds -> 3 cooldown waits, each growing (15, 30), then capped at 50 (would be 60 uncapped).
    assert sleeps == [15.0, 30.0, 50.0]


def test_refresh_user_tokens_other_failures_are_not_retried(monkeypatch):
    """A non-429 failure (e.g. the account no longer exists) is left alone immediately -- never
    burns a round waiting on something a cooldown can't fix."""
    users = [{"id": "gone", "email": "loadtest+0@example.invalid", "password": "x"}]

    def handler(request):
        return httpx.Response(400, json={"error": "invalid_grant"})

    async def fake_sleep(seconds):
        raise AssertionError("must not sleep/retry on a non-429 failure")

    monkeypatch.setattr(lt.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(lt.httpx, "AsyncClient", _mock_transport_client_factory(handler))

    refreshed, failed = asyncio.run(lt._refresh_user_tokens(users, "https://x.supabase.co", "service-key"))
    assert refreshed == 0
    assert failed == ["gone"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
