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


def _full_outbound_sample(call_start, now, events=None):
    """_compute_outbound_metrics() alone doesn't include gateway_ms/error -- those are only ever
    added by _OutboundTracingTransport itself, right before _record_outbound_sample() is called
    for real (see server.py). Tests that record a sample directly need the same full shape."""
    sample = server._compute_outbound_metrics(call_start, now, events or {})
    sample["gateway_ms"] = None
    sample["error"] = None
    return sample


def _reset_outbound_state():
    server._outbound_samples.clear()
    server._chat_inflight.current = server._chat_inflight.peak = 0
    server._outbound_inflight.current = server._outbound_inflight.peak = 0


@pytest.fixture(autouse=True)
def _restore_env():
    saved_app_env = server.APP_ENV
    saved_loadtest_key = os.environ.get("LOADTEST_KEY")
    saved_async_client = server.async_client
    saved_redis_client = server.redis_client
    # Every test starts from a clean slate so one test's samples never leak into another's
    # percentiles -- _timing_samples/​_event_loop_lag_samples/_outbound_samples are plain
    # module-level dicts/deques, not request-scoped.
    server._timing_samples.clear()
    server._event_loop_lag_samples.clear()
    _reset_outbound_state()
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
    _reset_outbound_state()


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


def test_timing_step_labels_outbound_calls_even_without_an_endpoint_set():
    """No percentile sample is recorded without an endpoint (see test above), but the outbound
    label (read by _OutboundTracingTransport) must still be set -- a Supabase call made from
    /usage/summary or any other non-/chat route still needs to show up correctly named in the
    outbound-call breakdown."""
    server.APP_ENV = "staging"
    seen = {}

    async def run():
        async with server._timing_step("get_user_plan"):
            seen["label"] = server._outbound_label_var.get()
        seen["after"] = server._outbound_label_var.get()
    asyncio.run(run())
    assert seen["label"] == "get_user_plan"
    assert seen["after"] == "unlabeled"  # reset back to default once the block exits


def test_timing_step_labels_outbound_calls_under_an_endpoint_too():
    server.APP_ENV = "staging"
    seen = {}
    token = server._timing_endpoint_var.set("chat")
    try:
        async def run():
            async with server._timing_step("check_daily_limit"):
                seen["label"] = server._outbound_label_var.get()
        asyncio.run(run())
    finally:
        server._timing_endpoint_var.reset(token)
    assert seen["label"] == "check_daily_limit"  # bare step name, not "chat.check_daily_limit"


def test_time_coro_times_a_gather_branch_without_changing_its_result():
    server.APP_ENV = "staging"
    token = server._timing_endpoint_var.set("chat")

    async def branch():
        await asyncio.sleep(0.01)
        return "value"

    try:
        async def run():
            return await server._time_coro(branch(), "ncert_search")
        result = asyncio.run(run())
    finally:
        server._timing_endpoint_var.reset(token)
    assert result == "value"
    stats = server._timing_percentiles("chat.ncert_search")
    assert stats is not None and stats["n"] == 1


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


# ---------- _ncert_search_calls_per_chat ----------

def test_ncert_search_calls_per_chat_none_without_any_chat_requests():
    server.APP_ENV = "staging"
    assert server._ncert_search_calls_per_chat() is None
    server._record_timing("chat.ncert_search", 0.01)  # a step with no chat.total yet
    assert server._ncert_search_calls_per_chat() is None


def test_ncert_search_calls_per_chat_averages_over_the_window():
    server.APP_ENV = "staging"
    for _ in range(4):
        server._record_timing("chat.total", 1.0)
    for _ in range(6):  # 1.5 ncert_search calls/request on average over these 4 requests
        server._record_timing("chat.ncert_search", 0.02)
    assert server._ncert_search_calls_per_chat() == 1.5


def test_ncert_search_calls_per_chat_one_to_one_when_every_request_matches_once():
    server.APP_ENV = "staging"
    for _ in range(10):
        server._record_timing("chat.total", 1.0)
        server._record_timing("chat.ncert_search", 0.02)
    assert server._ncert_search_calls_per_chat() == 1.0


# ---------- _get_user_plan_calls_per_endpoint ----------

def test_get_user_plan_calls_per_endpoint_all_zero_without_any_requests():
    server.APP_ENV = "staging"
    out = server._get_user_plan_calls_per_endpoint()
    assert set(out) == {"chat", "heartbeat", "sync"}
    for endpoint_stats in out.values():
        assert endpoint_stats == {"calls": 0, "requests": 0, "per_request": None}


def test_get_user_plan_calls_per_endpoint_flags_chat_calling_it_twice():
    server.APP_ENV = "staging"
    for _ in range(5):
        server._record_timing("chat.total", 1.0)
        server._record_timing("chat.get_user_plan", 0.1)
        server._record_timing("chat.get_user_plan", 0.1)  # the known duplicate call, see get_user_plan's own call sites
    assert server._get_user_plan_calls_per_endpoint()["chat"] == {"calls": 10, "requests": 5, "per_request": 2.0}


def test_get_user_plan_calls_per_endpoint_tracks_heartbeat_and_sync_independently():
    server.APP_ENV = "staging"
    for _ in range(4):
        server._record_timing("heartbeat.total", 0.5)
        server._record_timing("heartbeat.get_user_plan", 0.1)
    for _ in range(3):
        server._record_timing("sync.total", 0.2)  # sync never calls get_user_plan today
    out = server._get_user_plan_calls_per_endpoint()
    assert out["heartbeat"] == {"calls": 4, "requests": 4, "per_request": 1.0}
    assert out["sync"] == {"calls": 0, "requests": 3, "per_request": 0.0}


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


def test_timed_chat_stream_tracks_chat_inflight_current_and_peak():
    server.APP_ENV = "staging"
    release = asyncio.Event()
    entered = asyncio.Event()

    async def source():
        entered.set()
        await release.wait()
        yield "chunk"

    async def run():
        token = server._timing_request_start_var.set(server.time.monotonic())
        try:
            task = asyncio.create_task(_drain_text(server._timed_chat_stream(source())))
            await entered.wait()
            mid_current, mid_peak = server._chat_inflight.current, server._chat_inflight.peak
            release.set()
            await task
        finally:
            server._timing_request_start_var.reset(token)
        return mid_current, mid_peak

    mid_current, mid_peak = asyncio.run(run())
    assert mid_current == 1
    assert mid_peak == 1
    assert server._chat_inflight.current == 0  # back to 0 once the stream finished
    assert server._chat_inflight.peak == 1  # peak is never reset back down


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


@pytest.fixture(scope="module")
def _shared_test_client():
    # One TestClient for the whole module instead of one per test -- each instantiation spins up
    # its own anyio portal thread that Windows doesn't reap immediately, and this file's test
    # count (now ~10 tests using this fixture) was enough to starve handle duplication in a
    # LATER, unrelated subprocess-based test (OSError: [WinError 50] in test_staging_env_markers.py
    # /test_admin_password_hygiene.py/test_rate_limits.py) once the whole suite ran together.
    # server.app itself is a singleton regardless of how many TestClient wrappers point at it, so
    # sharing one here changes nothing about what any individual test observes.
    return TestClient(server.app)


@pytest.fixture
def timing_client(_shared_test_client):
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(_fake_supabase_handler))
    server.redis_client = None
    return _shared_test_client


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
    assert body["ncert_search_calls_per_chat"] is None  # no chat.ncert_search/chat.total samples seeded
    assert set(body["get_user_plan_calls_per_endpoint"]) == {"chat", "heartbeat", "sync"}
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


# ---------- _compute_outbound_metrics ----------

def test_compute_outbound_metrics_new_connection_full_breakdown():
    t0 = 100.0
    events = {
        "connection.connect_tcp.started": t0 + 0.01,
        "connection.connect_tcp.complete": t0 + 0.05,
        "connection.start_tls.started": t0 + 0.05,
        "connection.start_tls.complete": t0 + 0.09,
        "http11.send_request_headers.started": t0 + 0.09,
        "http11.send_request_headers.complete": t0 + 0.10,
        "http11.send_request_body.complete": t0 + 0.10,
        "http11.receive_response_headers.started": t0 + 0.10,
        "http11.receive_response_headers.complete": t0 + 0.30,
        "http11.receive_response_body.started": t0 + 0.30,
        "http11.receive_response_body.complete": t0 + 0.32,
    }
    m = server._compute_outbound_metrics(t0, t0 + 0.32, events)
    assert m["new_connection"] is True
    assert m["pool_wait"] == pytest.approx(0.01, abs=1e-6)
    assert m["connect"] == pytest.approx(0.04, abs=1e-6)
    assert m["tls"] == pytest.approx(0.04, abs=1e-6)
    assert m["send"] == pytest.approx(0.01, abs=1e-6)
    assert m["ttfb"] == pytest.approx(0.20, abs=1e-6)
    assert m["body_read"] == pytest.approx(0.02, abs=1e-6)
    assert m["total"] == pytest.approx(0.32, abs=1e-6)


def test_compute_outbound_metrics_reused_connection_has_no_connect_or_tls():
    t0 = 200.0
    events = {
        "http11.send_request_headers.started": t0 + 0.002,  # pool_wait
        "http11.send_request_headers.complete": t0 + 0.003,
        "http11.receive_response_headers.started": t0 + 0.003,
        "http11.receive_response_headers.complete": t0 + 0.05,
    }
    m = server._compute_outbound_metrics(t0, t0 + 0.05, events)
    assert m["new_connection"] is False
    assert m["connect"] == 0.0
    assert m["tls"] == 0.0
    assert m["pool_wait"] == pytest.approx(0.002, abs=1e-6)
    assert m["body_read"] == 0.0  # never read in this call


def test_compute_outbound_metrics_no_events_is_all_zero_but_has_total():
    # What a transport double (httpx.MockTransport) that never fires httpcore's trace extension
    # at all leaves behind -- see _OutboundTracingTransport's own docstring.
    m = server._compute_outbound_metrics(300.0, 300.5, {})
    assert m["new_connection"] is False
    assert m["pool_wait"] == pytest.approx(0.5, abs=1e-6)  # first_event falls back to `now`...
    assert m["connect"] == m["tls"] == m["send"] == m["ttfb"] == m["body_read"] == 0.0
    assert m["total"] == pytest.approx(0.5, abs=1e-6)


# ---------- _OutboundTracingTransport ----------

class _FakeHttpcoreTransport(httpx.AsyncBaseTransport):
    """Stand-in for httpcore's real connection pool: fires the same trace event NAMES a real
    new-connection HTTP/1.1 request would, in the same order, through whatever trace callback the
    request carries in request.extensions["trace"] -- lets _OutboundTracingTransport's own
    finalize-on-response_closed logic be tested without a real network call. response_closed is
    fired from a background task AFTER handle_async_request returns, exactly like the real
    httpcore/httpx body-read-happens-later ordering this diagnosis relies on (see
    _OutboundTracingTransport's docstring) -- the test awaits it explicitly via `closed`."""
    def __init__(self, status_code=200, headers=None, fail=False):
        self.status_code = status_code
        self.headers = headers or {}
        self.fail = fail
        self.closed = asyncio.Event()

    async def handle_async_request(self, request):
        trace = request.extensions.get("trace")
        async def fire(name, info=None):
            if trace:
                await trace(name, info or {})
        await fire("connection.connect_tcp.started")
        await fire("connection.connect_tcp.complete")
        await fire("http11.send_request_headers.started")
        await fire("http11.send_request_headers.complete")

        async def _close_later():
            await fire("http11.receive_response_body.started")
            await asyncio.sleep(0.01)
            await fire("http11.receive_response_body.complete")
            if self.fail:
                await fire("http11.response_closed.failed", {"exception": RuntimeError("boom")})
            else:
                await fire("http11.response_closed.complete")
            self.closed.set()

        await fire("http11.receive_response_headers.started")
        await fire("http11.receive_response_headers.complete")
        asyncio.create_task(_close_later())
        return httpx.Response(self.status_code, headers=self.headers, request=request)


def test_outbound_tracing_transport_records_sample_and_refines_body_read_later():
    server.APP_ENV = "staging"
    fake = _FakeHttpcoreTransport(headers={"x-envoy-upstream-service-time": "42"})
    transport = server._OutboundTracingTransport(fake)

    async def run():
        token = server._outbound_label_var.set("get_user_plan")
        try:
            request = httpx.Request("GET", "https://example.test/rest/v1/user_plan")
            response = await transport.handle_async_request(request)
            mid_current = server._outbound_inflight.current
            await fake.closed.wait()
        finally:
            server._outbound_label_var.reset(token)
        return response, mid_current

    response, mid_current = asyncio.run(run())
    assert response.status_code == 200
    assert mid_current == 0  # decremented the moment headers came back, not when the body closed
    stats = server._outbound_percentiles("get_user_plan")
    assert stats is not None and stats["n"] == 1
    assert stats["new_connections"] == 1
    assert stats["reused_connections"] == 0
    assert stats["gateway_ms_avg"] == 42.0
    assert stats["errors"] == 0
    # body_read was refined in place once response_closed fired, well after handle_async_request
    # itself returned -- this is the whole point of the design (see the class docstring).
    assert stats["body_read"]["max"] > 0.0


def test_outbound_tracing_transport_marks_error_on_response_closed_failed():
    server.APP_ENV = "staging"
    fake = _FakeHttpcoreTransport(fail=True)
    transport = server._OutboundTracingTransport(fake)

    async def run():
        token = server._outbound_label_var.set("check_daily_limit")
        try:
            request = httpx.Request("GET", "https://example.test/rest/v1/usage_log")
            await transport.handle_async_request(request)
            await fake.closed.wait()
        finally:
            server._outbound_label_var.reset(token)

    asyncio.run(run())
    stats = server._outbound_percentiles("check_daily_limit")
    assert stats["errors"] == 1


def test_outbound_tracing_transport_records_on_connection_failure():
    server.APP_ENV = "staging"

    class _FailingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.ConnectError("connection refused")

    transport = server._OutboundTracingTransport(_FailingTransport())

    async def run():
        token = server._outbound_label_var.set("auth_check")
        try:
            request = httpx.Request("GET", "https://example.test/auth/v1/user")
            with pytest.raises(httpx.ConnectError):
                await transport.handle_async_request(request)
        finally:
            server._outbound_label_var.reset(token)

    asyncio.run(run())
    assert server._outbound_inflight.current == 0  # decremented even on a hard failure
    stats = server._outbound_percentiles("auth_check")
    assert stats["n"] == 1
    assert stats["errors"] == 1


def test_outbound_tracing_transport_with_a_mock_transport_double_records_zeroed_body_read():
    """httpx.MockTransport (used by every other test in this file) never fires httpcore's own
    trace extension at all -- confirms the transport still records a valid, complete sample in
    that case (see _OutboundTracingTransport's docstring), just with body_read=0."""
    server.APP_ENV = "staging"
    mock = httpx.MockTransport(lambda request: httpx.Response(200, json=[{"plan": "pro"}]))
    transport = server._OutboundTracingTransport(mock)

    async def run():
        token = server._outbound_label_var.set("get_user_plan")
        try:
            request = httpx.Request("GET", "https://example.test/rest/v1/user_plan")
            return await transport.handle_async_request(request)
        finally:
            server._outbound_label_var.reset(token)

    response = asyncio.run(run())
    assert response.status_code == 200
    stats = server._outbound_percentiles("get_user_plan")
    assert stats["n"] == 1
    assert stats["body_read"]["max"] == 0.0


def test_outbound_inflight_counter_tracks_current_and_peak():
    c = server._InflightCounter()
    c.inc()
    c.inc()
    assert c.current == 2 and c.peak == 2
    c.dec()
    assert c.current == 1 and c.peak == 2  # peak never drops back down
    c.dec()
    c.dec()  # one extra dec() must never go negative
    assert c.current == 0


def test_outbound_snapshot_only_includes_labels_with_samples():
    server._record_outbound_sample("get_user_plan", _full_outbound_sample(0.0, 0.1))
    snap = server._outbound_snapshot()
    assert "get_user_plan" in snap
    assert "nonexistent_label" not in snap
    assert snap["get_user_plan"]["n"] == 1


# ---------- GET /admin/loadtest-timing: new outbound_calls/inflight fields ----------

def test_loadtest_timing_includes_outbound_calls_and_inflight(timing_client):
    server.APP_ENV = "staging"
    os.environ["LOADTEST_KEY"] = "correct-horse-battery-staple"
    server._record_outbound_sample("auth_check", _full_outbound_sample(0.0, 0.05))
    server._chat_inflight.inc()
    resp = timing_client.get("/admin/loadtest-timing", headers={"X-Loadtest-Key": "correct-horse-battery-staple"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["outbound_calls"]["auth_check"]["n"] == 1
    assert body["inflight"] == {"chat_current": 1, "chat_peak": 1, "outbound_current": 0, "outbound_peak": 0}
    server._chat_inflight.dec()


# ---------- GET /admin/loadtest-supabase-probe ----------

def test_loadtest_probe_404_outside_staging(timing_client):
    server.APP_ENV = "production"
    resp = timing_client.get("/admin/loadtest-supabase-probe", headers={"X-Loadtest-Key": "whatever"})
    assert resp.status_code == 404


def test_loadtest_probe_403_without_or_with_wrong_key(timing_client):
    server.APP_ENV = "staging"
    os.environ["LOADTEST_KEY"] = "correct-horse-battery-staple"
    resp = timing_client.get("/admin/loadtest-supabase-probe")
    assert resp.status_code == 403
    resp = timing_client.get("/admin/loadtest-supabase-probe", headers={"X-Loadtest-Key": "wrong"})
    assert resp.status_code == 403


def test_loadtest_probe_200_fires_n_concurrent_calls_on_both_clients(timing_client, monkeypatch):
    server.APP_ENV = "staging"
    os.environ["LOADTEST_KEY"] = "correct-horse-battery-staple"
    # The probe's "brand-new client" branch builds its own httpx.AsyncClient from scratch (see
    # _new_probe_transport's own docstring) -- patched to the same MockTransport as
    # server.async_client so this test never makes a real network call either.
    monkeypatch.setattr(server, "_new_probe_transport", lambda: httpx.MockTransport(_fake_supabase_handler))
    resp = timing_client.get(
        "/admin/loadtest-supabase-probe?n=5", headers={"X-Loadtest-Key": "correct-horse-battery-staple"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["n"] == 5
    assert body["shared_client"]["n"] == 5
    assert body["new_client"]["n"] == 5
    assert body["shared_client"]["p50"] is not None
    assert body["new_client"]["p50"] is not None
    raw = resp.text
    for secret in (os.environ["LOADTEST_KEY"], server.SUPABASE_SERVICE_KEY, server.SUPABASE_URL):
        assert secret not in raw


def test_loadtest_probe_n_is_capped(timing_client, monkeypatch):
    server.APP_ENV = "staging"
    os.environ["LOADTEST_KEY"] = "correct-horse-battery-staple"
    monkeypatch.setattr(server, "_new_probe_transport", lambda: httpx.MockTransport(_fake_supabase_handler))
    resp = timing_client.get(
        f"/admin/loadtest-supabase-probe?n={server._LOADTEST_PROBE_MAX_N + 500}",
        headers={"X-Loadtest-Key": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200
    assert resp.json()["n"] == server._LOADTEST_PROBE_MAX_N


def test_loadtest_probe_n_has_a_floor(timing_client, monkeypatch):
    server.APP_ENV = "staging"
    os.environ["LOADTEST_KEY"] = "correct-horse-battery-staple"
    monkeypatch.setattr(server, "_new_probe_transport", lambda: httpx.MockTransport(_fake_supabase_handler))
    resp = timing_client.get(
        "/admin/loadtest-supabase-probe?n=0", headers={"X-Loadtest-Key": "correct-horse-battery-staple"}
    )
    assert resp.status_code == 200
    assert resp.json()["n"] == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
