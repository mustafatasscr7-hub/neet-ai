"""Staging-only step-timing instrumentation for the loadtest/ diagnosis (see loadtest/README.md
and GET /admin/loadtest-timing): per-step p50/p95/p99/max for /chat, /session/heartbeat and
/chats/sync, the event-loop lag monitor, and the admin endpoint that reads both back.

Fully offline: Supabase is an httpx.MockTransport, same pattern as test_chats_sync.py; Redis is
never configured (server.redis_client stays None, same as every other test here), so the
endpoint's own round-trip check reports {"configured": False} without touching a real Redis.

Run with: pytest test_loadtest_timing.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import conftest  # noqa: F401 -- dummy provider-key env vars before server.py's module load
import httpx
import pytest
import server
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _restore_env():
    saved_app_env = server.APP_ENV
    saved_loadtest_key = os.environ.get("LOADTEST_KEY")
    saved_async_client = server.async_client
    saved_redis_client = server.redis_client
    # Every test starts from a clean slate so one test's samples never leak into another's
    # percentiles -- _timing_samples/​_event_loop_lag_samples are plain module-level dicts/deques,
    # not request-scoped.
    server._timing_samples.clear()
    server._event_loop_lag_samples.clear()
    yield
    server.APP_ENV = saved_app_env
    server.async_client = saved_async_client
    server.redis_client = saved_redis_client
    if saved_loadtest_key is None:
        os.environ.pop("LOADTEST_KEY", None)
    else:
        os.environ["LOADTEST_KEY"] = saved_loadtest_key
    server._timing_samples.clear()
    server._event_loop_lag_samples.clear()


# ---------- _timing_step / _record_timing / _timing_percentiles ----------

def test_timing_step_is_noop_outside_staging():
    server.APP_ENV = "production"
    token = server._timing_endpoint_var.set("chat")
    try:
        async def run():
            async with server._timing_step("auth_check"):
                pass
        asyncio.run(run())
    finally:
        server._timing_endpoint_var.reset(token)
    assert server._timing_percentiles("chat.auth_check") is None


def test_timing_step_is_noop_without_an_endpoint_set():
    server.APP_ENV = "staging"
    # _timing_endpoint_var defaults to "" -- this is the normal case for every OTHER endpoint
    # that happens to share one of the timed helpers (get_user_plan, etc.), e.g. /solve.
    async def run():
        async with server._timing_step("get_user_plan"):
            pass
    asyncio.run(run())
    assert server._timing_percentiles("get_user_plan") is None
    assert server._timing_percentiles(".get_user_plan") is None


def test_timing_step_records_under_endpoint_dot_step():
    server.APP_ENV = "staging"
    token = server._timing_endpoint_var.set("chat")
    try:
        async def run():
            async with server._timing_step("get_user_plan"):
                await asyncio.sleep(0.01)
        asyncio.run(run())
    finally:
        server._timing_endpoint_var.reset(token)
    stats = server._timing_percentiles("chat.get_user_plan")
    assert stats is not None, server._timing_samples
    assert stats["n"] == 1
    assert stats["p50"] >= 0.01
    assert stats["max"] >= stats["p50"]


def test_timing_percentiles_and_snapshot_basic_shape():
    server.APP_ENV = "staging"
    for v in (0.01, 0.02, 0.03, 0.04, 0.10):
        server._record_timing("chat.rate_limit", v)
    stats = server._timing_percentiles("chat.rate_limit")
    assert stats["n"] == 5
    assert stats["max"] == 0.10
    assert stats["p50"] == 0.03  # middle of 5 sorted values
    snap = server._timing_snapshot()
    assert snap["chat.rate_limit"] == stats
    assert "nonexistent.step" not in snap


def test_record_timing_prunes_samples_older_than_the_window():
    server.APP_ENV = "staging"
    now = server.time.monotonic()
    dq = server._timing_samples["chat.auth_check"]
    dq.append((now - server._TIMING_WINDOW_SECONDS - 5, 0.5))  # stale, must be pruned
    server._record_timing("chat.auth_check", 0.02)
    stats = server._timing_percentiles("chat.auth_check")
    assert stats["n"] == 1
    assert stats["max"] == 0.02


# ---------- Event-loop lag ----------

def test_event_loop_lag_percentiles_empty_is_none():
    assert server._event_loop_lag_percentiles() is None


def test_event_loop_lag_percentiles_basic_shape():
    now = server.time.monotonic()
    for v in (0.0, 0.001, 0.002, 0.05):
        server._event_loop_lag_samples.append((now, v))
    stats = server._event_loop_lag_percentiles()
    assert stats["n"] == 4
    assert stats["max"] == 0.05
    assert "p99" not in stats  # spec: event-loop lag reports p50/p95/max only


# ---------- _staging_timing_middleware ----------

class _FakeURL:
    def __init__(self, path):
        self.path = path


class _FakeRequest:
    def __init__(self, path):
        self.url = _FakeURL(path)


def test_middleware_sets_endpoint_and_records_total_for_sync_and_heartbeat():
    server.APP_ENV = "staging"

    async def run():
        seen = {}

        async def fake_call_next(request):
            seen["endpoint"] = server._timing_endpoint_var.get()
            seen["start_is_set"] = server._timing_request_start_var.get() > 0
            return "sync-response"

        result = await server._staging_timing_middleware(_FakeRequest("/chats/sync"), fake_call_next)
        assert result == "sync-response"
        assert seen["endpoint"] == "sync"
        assert seen["start_is_set"] is True

    asyncio.run(run())
    stats = server._timing_percentiles("sync.total")
    assert stats is not None
    assert stats["n"] == 1


def test_middleware_skips_total_for_chat_itself():
    """/chat's own total/until-stream-start are recorded by _timed_chat_stream once the whole
    stream finishes, not here -- call_next() returns once headers are ready, well before a
    streamed body is actually done sending, so a "chat.total" written here would just be a
    mislabeled time-to-headers number."""
    server.APP_ENV = "staging"

    async def run():
        async def fake_call_next(request):
            return "chat-response"
        return await server._staging_timing_middleware(_FakeRequest("/chat"), fake_call_next)

    result = asyncio.run(run())
    assert result == "chat-response"
    assert server._timing_percentiles("chat.total") is None


def test_middleware_ignores_unrelated_paths_and_production():
    server.APP_ENV = "staging"

    async def run():
        async def fake_call_next(request):
            return server._timing_endpoint_var.get()
        return await server._staging_timing_middleware(_FakeRequest("/solve"), fake_call_next)

    assert asyncio.run(run()) == ""  # untouched -- /solve isn't one of the three instrumented paths

    server.APP_ENV = "production"

    async def run2():
        async def fake_call_next(request):
            return server._timing_endpoint_var.get()
        return await server._staging_timing_middleware(_FakeRequest("/chats/sync"), fake_call_next)

    assert asyncio.run(run2()) == ""  # production: never touches the contextvar at all


# ---------- _timed_chat_stream ----------

def test_timed_chat_stream_records_first_chunk_and_total():
    server.APP_ENV = "staging"

    async def source():
        await asyncio.sleep(0.01)
        yield "hello "
        await asyncio.sleep(0.01)
        yield "world"

    async def run():
        token = server._timing_request_start_var.set(server.time.monotonic())
        try:
            out = "".join([c async for c in server._timed_chat_stream(source())])
        finally:
            server._timing_request_start_var.reset(token)
        return out

    out = asyncio.run(run())
    assert out == "hello world"
    first = server._timing_percentiles("chat.until_stream_start")
    total = server._timing_percentiles("chat.total")
    assert first is not None and total is not None
    assert total["max"] >= first["max"]


def test_timed_chat_stream_is_plain_passthrough_outside_staging():
    server.APP_ENV = "production"

    async def source():
        yield "a"
        yield "b"

    out = asyncio.run(_drain_text(server._timed_chat_stream(source())))
    assert out == "ab"
    assert server._timing_percentiles("chat.total") is None
    assert server._timing_percentiles("chat.until_stream_start") is None


async def _drain_text(gen):
    return "".join([c async for c in gen])


# ---------- GET /admin/loadtest-timing ----------

def _fake_supabase_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/rest/v1/neet_exam_dates":
        return httpx.Response(200, json=[{"year": 2027}])
    return httpx.Response(200, json=[])


@pytest.fixture
def timing_client():
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(_fake_supabase_handler))
    server.redis_client = None
    return TestClient(server.app)


def test_loadtest_timing_404_outside_staging(timing_client):
    server.APP_ENV = "production"
    resp = timing_client.get("/admin/loadtest-timing", headers={"X-Loadtest-Key": "whatever"})
    assert resp.status_code == 404


def test_loadtest_timing_403_without_or_with_wrong_key(timing_client):
    server.APP_ENV = "staging"
    os.environ["LOADTEST_KEY"] = "correct-horse-battery-staple"
    resp = timing_client.get("/admin/loadtest-timing")  # no header at all
    assert resp.status_code == 403
    resp = timing_client.get("/admin/loadtest-timing", headers={"X-Loadtest-Key": "wrong"})
    assert resp.status_code == 403


def test_loadtest_timing_403_when_loadtest_key_unset_even_with_a_header(timing_client):
    server.APP_ENV = "staging"
    os.environ.pop("LOADTEST_KEY", None)
    resp = timing_client.get("/admin/loadtest-timing", headers={"X-Loadtest-Key": ""})
    assert resp.status_code == 403


def test_loadtest_timing_200_with_correct_key_shape_and_no_secrets(timing_client):
    server.APP_ENV = "staging"
    os.environ["LOADTEST_KEY"] = "correct-horse-battery-staple"
    server._record_timing("chat.auth_check", 0.05)  # pre-seed one step so "steps" isn't empty
    resp = timing_client.get("/admin/loadtest-timing", headers={"X-Loadtest-Key": "correct-horse-battery-staple"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["env"] == "staging"
    assert "region" in body
    assert body["steps"]["chat.auth_check"]["n"] == 1
    assert body["event_loop_lag_seconds"] is None or "p50" in body["event_loop_lag_seconds"]
    assert body["round_trip_seconds"]["redis"] == {"configured": False}
    supabase_rt = body["round_trip_seconds"]["supabase"]
    assert supabase_rt["n"] == 10  # ten pings, per spec
    assert supabase_rt["p50"] is not None and supabase_rt["max"] is not None
    # No secret ever leaves this endpoint: no key material, no connection string, nothing from
    # SUPABASE_SERVICE_KEY/LOADTEST_KEY/ADMIN_PASSWORD appears anywhere in the raw response body.
    raw = resp.text
    for secret in (os.environ["LOADTEST_KEY"], server.SUPABASE_SERVICE_KEY, server.SUPABASE_URL):
        assert secret not in raw


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
