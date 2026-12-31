"""Tests for the 2026-12-31 chat-backend audit fix round, Tasks 2-5 (Task 1's invalid
"gemini-3.5-pro" model id was already fixed 2026-12-25 -- see test_ncert_formula_from_image.py --
and needed no new work here):

Task 2: the Gemini explicit system-prompt cache (_get_gemini_system_cache) is now gated behind
GEMINI_SYSTEM_CACHE_ENABLED, default off -- real provider_usage_log numbers (9 cache creations
costing $0.1063/30d, against $0.0473 total for the 14 Gemini /chat answers that cache exists to
make cheaper) showed it was a net loss at this call volume.

Task 3: provider_usage_log now gets a zero-cost "failed:<ExceptionType>" row for a fallback
provider that ALSO fails (not just the primary, which already logged one), and for a Gemini
media call that fails outright (previously logged nothing at all). _get_provider_usage_rows_ok_only
is the new shared read path that excludes those rows from every count/match that reads this table.

Task 4: /chat-summary's max_tokens raised 500->900, and a summary that still gets cut off is
trimmed back to its last complete sentence (or dropped entirely, via None, when there's no
complete sentence at all) before it's ever handed back for the next turn's system prompt.

Task 5: covered by test_rate_limits.py (GET /shares: 300/hour) and
test_worker_healthcheck_timeout.py (timeout_graceful_shutdown=130) -- not duplicated here.

Fully offline: every provider/Supabase call is a fake, same shapes as test_cost_fixes.py /
test_provider_disconnect_cancellation.py. No real network call, no real AI provider.

Run with: python test_chat_backend_audit_fixes.py
"""
import asyncio
import os
import sys
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server

import pytest
from conftest import assert_no_new_check_failures

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


async def _drain(agen):
    out = []
    async for chunk in agen:
        out.append(chunk)
    return "".join(out)


async def _flush_background_tasks():
    """The failed-attempt logging this file tests fires via a bare asyncio.create_task (same
    fire-and-forget pattern as every other provider_usage_log write -- see log_provider_usage's
    own docstring), never awaited by the caller. A few no-op event-loop turns give those already-
    scheduled tasks a chance to actually run before a test inspects what they recorded."""
    for _ in range(5):
        await asyncio.sleep(0)


def _mute_alerts():
    """_alert_all_providers_down tries Telegram when creds are set -- forced off regardless of
    the ambient test environment's real env vars, same pattern test_client_errors.py uses for the
    opposite (forcing them ON); returns the saved values to restore in a finally block."""
    saved = (server.TELEGRAM_BOT_TOKEN, server.TELEGRAM_CHAT_ID)
    server.TELEGRAM_BOT_TOKEN, server.TELEGRAM_CHAT_ID = None, None
    return saved


# ==================================================================================
# Task 2: Gemini system-prompt cache gated behind GEMINI_SYSTEM_CACHE_ENABLED
# ==================================================================================

def test_gemini_cache_disabled_by_default():
    print("\n# [Task 2] GEMINI_SYSTEM_CACHE_ENABLED defaults to False (real numbers showed a net loss)")
    check("default (no env var set in this process) is False", server.GEMINI_SYSTEM_CACHE_ENABLED is False)


def test_gemini_cache_returns_none_and_never_touches_the_client_when_disabled():
    print("\n# [Task 2] _get_gemini_system_cache: disabled -> None immediately, no Gemini call at all")

    class _ExplodingCaches:
        async def create(self, **kw):
            raise AssertionError("caches.create must never be called while the cache is disabled")

    async def body():
        saved_enabled, saved_client = server.GEMINI_SYSTEM_CACHE_ENABLED, server.gemini_client
        server.GEMINI_SYSTEM_CACHE_ENABLED = False
        server.gemini_client = SimpleNamespace(aio=SimpleNamespace(caches=_ExplodingCaches()))
        try:
            result = await server._get_gemini_system_cache()
            check("returns None (the same fallback a real cache-creation failure already uses)", result is None, result)
        finally:
            server.GEMINI_SYSTEM_CACHE_ENABLED, server.gemini_client = saved_enabled, saved_client

    asyncio.run(body())


def test_gemini_cache_enabled_via_flag_still_creates_and_logs_storage_cost():
    print("\n# [Task 2] re-enabled (GEMINI_SYSTEM_CACHE_ENABLED=True) -- create+log-storage-cost behavior is unchanged")

    async def body():
        saved_enabled, saved_client = server.GEMINI_SYSTEM_CACHE_ENABLED, server.gemini_client
        saved_name, saved_hash, saved_expire = server._gemini_cache_name, server._gemini_cache_hash, server._gemini_cache_expire_at
        saved_log = server.log_provider_usage
        logged = []

        async def rec(*a, **k):
            logged.append(SimpleNamespace(args=a, kwargs=k))

        server.GEMINI_SYSTEM_CACHE_ENABLED = True
        server._gemini_cache_name = server._gemini_cache_hash = server._gemini_cache_expire_at = None
        created = SimpleNamespace(
            name="cachedContents/abc",
            expire_time=datetime.now(timezone.utc) + timedelta(hours=1),
            usage_metadata=SimpleNamespace(total_token_count=13717),
        )

        async def create(**kw):
            return created

        server.gemini_client = SimpleNamespace(aio=SimpleNamespace(caches=SimpleNamespace(create=create)))
        server.log_provider_usage = rec
        try:
            result = await server._get_gemini_system_cache()
            check("still creates and returns the cache name when explicitly enabled", result == "cachedContents/abc", result)
            check("storage cost was logged once, tagged /gemini-cache-storage",
                  len(logged) == 1 and logged[0].args[5] == "/gemini-cache-storage", logged)
            # cache_tokens(13717) * $1.00/1e6-token-hour * 1h = ~$0.0137 -- same formula as before,
            # just confirming the gate didn't also change the economics it's gating.
            check("storage cost matches cache_tokens * rate * TTL-hours", abs(logged[0].args[4] - 13717 / 1_000_000) < 1e-9, logged[0].args[4])
        finally:
            server.GEMINI_SYSTEM_CACHE_ENABLED, server.gemini_client, server.log_provider_usage = saved_enabled, saved_client, saved_log
            server._gemini_cache_name, server._gemini_cache_hash, server._gemini_cache_expire_at = saved_name, saved_hash, saved_expire

    asyncio.run(body())


# ==================================================================================
# Task 3: failed/fallback-exhausted attempts now land in provider_usage_log
# ==================================================================================

def test_fallback_also_failing_is_logged_separately_from_the_primarys_failure():
    print("\n# [Task 3] both primary AND fallback fail before first token -> BOTH get their own failed row")

    async def failing_deepseek(*a, **k):
        raise RuntimeError("deepseek down")
        yield  # pragma: no cover -- makes this an async generator function

    async def failing_qwen(*a, **k):
        raise ConnectionError("qwen down")
        yield  # pragma: no cover

    async def body():
        saved = (server._stream_qwen, server._stream_deepseek, server._is_deepseek_peak_hour, server.log_provider_usage)
        saved_alerts = _mute_alerts()
        logged = []

        async def rec(*a, **k):
            logged.append(SimpleNamespace(args=a, kwargs=k))

        server._stream_deepseek = failing_deepseek
        server._stream_qwen = failing_qwen
        server._is_deepseek_peak_hour = lambda: False  # off-peak -> DeepSeek primary, Qwen fallback
        server.log_provider_usage = rec
        try:
            raised = None
            try:
                await _drain(server._stream_with_peak_fallback("sys", [], "u1", "1.2.3.4", "/chat"))
            except Exception as e:
                raised = e
            await _flush_background_tasks()
            check("the exhausted-request exception still propagates (both providers really are down)",
                  isinstance(raised, ConnectionError), raised)
            check("exactly two failed rows were logged (primary, then fallback)", len(logged) == 2, logged)
            if len(logged) == 2:
                check("primary (DeepSeek) logged failed:RuntimeError, zero cost/tokens",
                      logged[0].args[0] == server.DEEPSEEK_MODEL and logged[0].kwargs.get("status") == "failed:RuntimeError"
                      and logged[0].args[2:5] == (0, 0, 0), logged[0])
                check("fallback (Qwen) logged failed:ConnectionError, zero cost/tokens",
                      logged[1].args[0] == "qwen-flash" and logged[1].kwargs.get("status") == "failed:ConnectionError"
                      and logged[1].args[2:5] == (0, 0, 0), logged[1])
                check("both rows are tagged with the real endpoint", logged[0].args[5] == "/chat" and logged[1].args[5] == "/chat", logged)
        finally:
            server._stream_qwen, server._stream_deepseek, server._is_deepseek_peak_hour, server.log_provider_usage = saved
            server.TELEGRAM_BOT_TOKEN, server.TELEGRAM_CHAT_ID = saved_alerts

    asyncio.run(body())


def test_fallback_that_already_streamed_content_is_not_mislabeled_as_a_clean_failure():
    print("\n# [Task 3] fallback fails AFTER its first chunk -> no failed row for it (unretriable either way, same rule as the primary's)")

    async def failing_deepseek(*a, **k):
        raise RuntimeError("deepseek down")
        yield  # pragma: no cover

    async def partial_then_failing_qwen(*a, **k):
        yield "partial "
        raise RuntimeError("qwen died mid-stream")

    async def body():
        saved = (server._stream_qwen, server._stream_deepseek, server._is_deepseek_peak_hour, server.log_provider_usage)
        saved_alerts = _mute_alerts()
        logged = []

        async def rec(*a, **k):
            logged.append(SimpleNamespace(args=a, kwargs=k))

        server._stream_deepseek = failing_deepseek
        server._stream_qwen = partial_then_failing_qwen
        server._is_deepseek_peak_hour = lambda: False
        server.log_provider_usage = rec
        try:
            raised = None
            chunks = []
            try:
                async for c in server._stream_with_peak_fallback("sys", [], "u1", "1.2.3.4", "/chat"):
                    chunks.append(c)
            except Exception as e:
                raised = e
            await _flush_background_tasks()
            check("the mid-stream failure still propagates", isinstance(raised, RuntimeError), raised)
            check("the partial chunk was still delivered before the failure", chunks == ["partial "], chunks)
            check("only the primary's failed row exists -- the fallback's own (unretriable, already-streaming) failure isn't double-logged",
                  len(logged) == 1 and logged[0].kwargs.get("status") == "failed:RuntimeError" and logged[0].args[0] == server.DEEPSEEK_MODEL, logged)
        finally:
            server._stream_qwen, server._stream_deepseek, server._is_deepseek_peak_hour, server.log_provider_usage = saved
            server.TELEGRAM_BOT_TOKEN, server.TELEGRAM_CHAT_ID = saved_alerts

    asyncio.run(body())


def test_gemini_media_total_failure_is_logged_with_zero_cost():
    print("\n# [Task 3] _stream_gemini_media: total failure (no usage ever reached) now logs ONE failed row, zero cost")

    async def body():
        saved_client, saved_log = server.gemini_client, server.log_provider_usage
        saved_alerts = _mute_alerts()
        logged = []

        async def rec(*a, **k):
            logged.append(SimpleNamespace(args=a, kwargs=k))

        async def generate_content_stream(**kw):
            raise RuntimeError("gemini down")

        server.gemini_client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate_content_stream)))
        server.log_provider_usage = rec
        try:
            raised = None
            try:
                await _drain(server._stream_gemini_media(["doubt"], "image", [], "sys", "q", "u1", "1.2.3.4"))
            except Exception as e:
                raised = e
            await _flush_background_tasks()
            check("the failure still propagates (no silent swallow)", isinstance(raised, RuntimeError), raised)
            check("exactly one failed row was logged", len(logged) == 1, logged)
            if logged:
                check("logged as gemini-3.5-flash-lite, status failed:RuntimeError, zero cost/tokens, endpoint /chat",
                      logged[0].args[0] == "gemini-3.5-flash-lite" and logged[0].kwargs.get("status") == "failed:RuntimeError"
                      and logged[0].args[2:5] == (0, 0, 0) and logged[0].args[5] == "/chat", logged[0])
        finally:
            server.gemini_client, server.log_provider_usage = saved_client, saved_log
            server.TELEGRAM_BOT_TOKEN, server.TELEGRAM_CHAT_ID = saved_alerts

    asyncio.run(body())


class _FakeStatusAwareClient:
    """GET returns `rows` whenever the request's own `select` doesn't ask for "status", or when
    `missing_column` is False; when `missing_column` is True, a `select` that DOES ask for status
    gets a 400 with "column" in the body instead (the pre-migration shape), forcing the caller's
    own fallback retry."""
    def __init__(self, rows, missing_column=False):
        self.rows = rows
        self.missing_column = missing_column
        self.calls = []

    @staticmethod
    def _select_value(params):
        items = params.items() if isinstance(params, dict) else params
        return next((v for k, v in items if k == "select"), "")

    async def get(self, url, headers=None, params=None, **kw):
        self.calls.append(params)
        asked_for_status = "status" in self._select_value(params)
        if self.missing_column and asked_for_status:
            return SimpleNamespace(status_code=400, text='{"message":"column provider_usage_log.status does not exist"}', json=lambda: [])
        return SimpleNamespace(status_code=200, text="", json=lambda: self.rows)


def test_get_provider_usage_rows_ok_only_filters_non_ok_rows():
    print("\n# [Task 3] _get_provider_usage_rows_ok_only: a failed/timed-out row is excluded, an ok row survives")

    async def body():
        saved = server.async_client
        server.async_client = _FakeStatusAwareClient([
            {"provider": "deepseek-flash", "created_at": "t1", "status": "ok"},
            {"provider": "qwen-flash", "created_at": "t2", "status": "failed:TimeoutError"},
        ])
        try:
            rows = await server._get_provider_usage_rows_ok_only({"user_id": "eq.u1", "select": "provider,created_at"})
            check("only the ok row survives", [r["provider"] for r in rows] == ["deepseek-flash"], rows)
        finally:
            server.async_client = saved

    asyncio.run(body())


def test_get_provider_usage_rows_ok_only_falls_back_when_status_column_missing():
    print("\n# [Task 3] _get_provider_usage_rows_ok_only: status column not migrated yet -> retries without it, keeps the row")

    async def body():
        saved = server.async_client
        server.async_client = _FakeStatusAwareClient([{"provider": "deepseek-flash", "created_at": "t1"}], missing_column=True)
        try:
            rows = await server._get_provider_usage_rows_ok_only({"user_id": "eq.u1", "select": "provider,created_at"})
            check("falls back to the pre-migration query and keeps the row (implicitly ok)",
                  len(rows) == 1 and rows[0]["provider"] == "deepseek-flash", rows)
            check("two GET attempts were made (the status-asking one, then the fallback)", len(server.async_client.calls) == 2, server.async_client.calls)
        finally:
            server.async_client = saved

    asyncio.run(body())


def test_get_provider_usage_rows_ok_only_preserves_params_shape_and_repeated_keys():
    print("\n# [Task 3] _get_provider_usage_rows_ok_only: list-of-tuples params (repeated keys) still work, and keep their shape")

    async def body():
        saved = server.async_client
        client = _FakeStatusAwareClient([{"provider": "qwen-flash", "created_at": "t1", "status": "ok"}])
        server.async_client = client
        try:
            rows = await server._get_provider_usage_rows_ok_only([
                ("created_at", "gte.a"), ("created_at", "lte.b"), ("select", "provider,created_at"),
            ])
            check("works with repeated keys and returns the ok row", len(rows) == 1, rows)
            sent = client.calls[0]
            check("params stayed a list (not collapsed to a dict, which can't hold a repeated key)", isinstance(sent, list), sent)
            check("both created_at bounds were preserved in the actual request",
                  [k for k, _ in sent].count("created_at") == 2, sent)
        finally:
            server.async_client = saved

    asyncio.run(body())


def test_get_provider_usage_rows_ok_only_preserves_dict_shape():
    print("\n# [Task 3] _get_provider_usage_rows_ok_only: a dict-params caller still gets a dict-params request (usage_summary's own shape)")

    async def body():
        saved = server.async_client
        client = _FakeStatusAwareClient([{"provider": "deepseek-flash", "created_at": "t1", "status": "ok"}])
        server.async_client = client
        try:
            await server._get_provider_usage_rows_ok_only({"user_id": "eq.u1", "select": "provider,created_at"})
            sent = client.calls[0]
            check("params stayed a dict", isinstance(sent, dict), sent)
            check("status got appended to the existing select, not a second separate key", sent.get("select") == "provider,created_at,status", sent)
        finally:
            server.async_client = saved

    asyncio.run(body())


# ==================================================================================
# Task 4: /chat-summary truncation
# ==================================================================================

def test_trim_to_last_complete_sentence():
    print("\n# [Task 4] _trim_to_last_complete_sentence: cuts back to the last real sentence end")
    check("mid-word cutoff is trimmed back to the prior complete sentence",
          server._trim_to_last_complete_sentence("First fact here. Second fact that got cut off mid-wo") == "First fact here.")
    check("Hindi danda (\u0964) counts as a sentence end",
          server._trim_to_last_complete_sentence("\u092a\u0939\u0932\u093e \u0924\u0925\u094d\u092f\u0964 \u0905\u0927\u0942\u0930\u093e") == "\u092a\u0939\u0932\u093e \u0924\u0925\u094d\u092f\u0964")
    check("already-complete text (ends on punctuation) is returned unchanged",
          server._trim_to_last_complete_sentence("One fact. Another fact!") == "One fact. Another fact!")
    check("no sentence-ending punctuation anywhere -> None (nothing salvageable)",
          server._trim_to_last_complete_sentence("one long unfinished clause with no punctuation at all") is None)


class _FakeDeepSeekCreateClient:
    def __init__(self, text, stop_reason, output_tokens=80):
        self.kwargs = None
        self._resp = SimpleNamespace(
            content=[SimpleNamespace(text=text)],
            usage=SimpleNamespace(input_tokens=400, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=output_tokens),
            stop_reason=stop_reason,
        )
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kw):
        self.kwargs = kw
        return self._resp


def test_update_running_summary_uses_the_raised_token_cap():
    print("\n# [Task 4] _update_running_summary now asks DeepSeek for 900 tokens (raised from 500)")

    async def body():
        saved_client, saved_log = server.deepseek_async_client, server.log_provider_usage
        logged = []

        async def rec(*a, **k):
            logged.append(SimpleNamespace(args=a, kwargs=k))

        client = _FakeDeepSeekCreateClient("Updated summary.", "end_turn")
        server.deepseek_async_client = client
        server.log_provider_usage = rec
        try:
            result = await server._update_running_summary("prev", "q", "a", "u1", "1.2.3.4")
            check("max_tokens=900 (raised from 500)", client.kwargs["max_tokens"] == 900, client.kwargs)
            check("a clean (non-truncated) summary is returned as-is", result == "Updated summary.", result)
            check("logged to /chat-summary (not the -truncated variant)", logged and logged[0].args[5] == "/chat-summary", logged)
        finally:
            server.deepseek_async_client, server.log_provider_usage = saved_client, saved_log

    asyncio.run(body())


def test_update_running_summary_trims_a_truncated_result_before_returning_it():
    print("\n# [Task 4] a truncated DeepSeek response is trimmed to its last complete sentence before being returned")

    async def body():
        saved_client, saved_log = server.deepseek_async_client, server.log_provider_usage
        logged = []

        async def rec(*a, **k):
            logged.append(SimpleNamespace(args=a, kwargs=k))

        server.deepseek_async_client = _FakeDeepSeekCreateClient(
            "First fact here. Second fact that got cut off mid-wo", "max_tokens", output_tokens=900)
        server.log_provider_usage = rec
        try:
            result = await server._update_running_summary("prev", "q", "a", "u1", "1.2.3.4")
            check("the dangling half-sentence was trimmed off before being returned", result == "First fact here.", result)
            check("still logged to /chat-summary-truncated with output_capped=True (the real DeepSeek call is unaffected by the trim)",
                  logged and logged[0].args[5] == "/chat-summary-truncated" and logged[0].kwargs.get("output_capped") is True, logged)
        finally:
            server.deepseek_async_client, server.log_provider_usage = saved_client, saved_log

    asyncio.run(body())


def test_update_running_summary_returns_none_when_nothing_is_salvageable():
    print("\n# [Task 4] a truncated response with no sentence-ending punctuation at all returns None (fails safe)")

    async def body():
        saved_client, saved_log = server.deepseek_async_client, server.log_provider_usage
        logged = []

        async def rec(*a, **k):
            logged.append(SimpleNamespace(args=a, kwargs=k))

        server.deepseek_async_client = _FakeDeepSeekCreateClient(
            "one long unfinished clause with no punctuation at all", "max_tokens", output_tokens=900)
        server.log_provider_usage = rec
        try:
            result = await server._update_running_summary("prev", "q", "a", "u1", "1.2.3.4")
            check("returns None -- the caller keeps the old summary unchanged, exactly like any other failure here", result is None, result)
            check("the real call's cost is still logged even though nothing was returned to the caller",
                  logged and logged[0].args[5] == "/chat-summary-truncated", logged)
        finally:
            server.deepseek_async_client, server.log_provider_usage = saved_client, saved_log

    asyncio.run(body())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for fn in (
        test_gemini_cache_disabled_by_default,
        test_gemini_cache_returns_none_and_never_touches_the_client_when_disabled,
        test_gemini_cache_enabled_via_flag_still_creates_and_logs_storage_cost,
        test_fallback_also_failing_is_logged_separately_from_the_primarys_failure,
        test_fallback_that_already_streamed_content_is_not_mislabeled_as_a_clean_failure,
        test_gemini_media_total_failure_is_logged_with_zero_cost,
        test_get_provider_usage_rows_ok_only_filters_non_ok_rows,
        test_get_provider_usage_rows_ok_only_falls_back_when_status_column_missing,
        test_get_provider_usage_rows_ok_only_preserves_params_shape_and_repeated_keys,
        test_get_provider_usage_rows_ok_only_preserves_dict_shape,
        test_trim_to_last_complete_sentence,
        test_update_running_summary_uses_the_raised_token_cap,
        test_update_running_summary_trims_a_truncated_result_before_returning_it,
        test_update_running_summary_returns_none_when_nothing_is_salvageable,
    ):
        fn()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
