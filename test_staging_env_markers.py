"""Staging-environment markers added for the `staging` branch:
  - APP_ENV=staging adds `X-Robots-Tag: noindex` to every response (see
    server._StagingRobotsMiddleware) and makes /health/ready report {"env": "staging"}.
  - APP_ENV=staging adds https://dev.neet-ai.com, https://neet-ai-staging.vercel.app and the
    https://neet-ai-staging-git-<slug>-tass7.vercel.app preview pattern to CORSMiddleware's
    allow_origins/allow_origin_regex. With APP_ENV not staging (the default), both stay
    byte-for-byte identical to main's -- this is what fixed the staging frontend's CORS
    preflight (OPTIONS) failing with 400 on /chat, /chats/sync, /title, /me/settings,
    /usage/summary, /shares, /session/heartbeat and /merge-guest-usage.
  - vercel.json's CSP connect-src (both header blocks) includes the staging backend and the
    staging Supabase project, alongside every production address.

The conditional `if APP_ENV == "staging": app.add_middleware(...)` only runs at module import
time, and this suite's own conftest.py never sets APP_ENV -- so the "it actually turns on"
half of this is checked in a fresh subprocess with APP_ENV=staging set, not by monkeypatching
the already-imported module (which can't retroactively change the middleware stack FastAPI
already built).

Run with: pytest test_staging_env_markers.py
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import conftest  # noqa: F401  -- sets dummy provider-key env vars before server.py's module load
import server
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))


def get_cors_kwargs():
    for m in server.app.user_middleware:
        if m.cls is CORSMiddleware:
            return m.kwargs
    raise AssertionError("CORSMiddleware not found on server.app")


_MAIN_ALLOW_ORIGIN_REGEX = (
    r"^(http://(localhost|127\.0\.0\.1)(:\d+)?"
    r"|https://neet-ai-git-[a-z0-9-]+-tass7\.vercel\.app)$"
)

_CORS_PREFLIGHT_HEADERS = "Authorization, Content-Type, X-Device-Id"

# The exact endpoints the reported bug named: the staging frontend's preflight (OPTIONS) to
# each of these returned 400, so chat failed with "Something went wrong".
_BUG_REPORT_PATHS = [
    "/chat", "/chats/sync", "/title", "/me/settings", "/usage/summary",
    "/shares", "/session/heartbeat", "/merge-guest-usage",
]

# The two origins this fix adds, plus dev.neet-ai.com (already there, now gated the same way).
_STAGING_ONLY_ORIGINS = [
    "https://dev.neet-ai.com",
    "https://neet-ai-staging.vercel.app",
    "https://neet-ai-staging-git-some-branch-tass7.vercel.app",
]


def _preflight(client, origin, path="/chat"):
    return client.options(path, headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": _CORS_PREFLIGHT_HEADERS,
    })


def test_cors_allowlist_in_production_mode_matches_main_exactly():
    """This test process's own APP_ENV is the non-staging default (see
    test_robots_middleware_not_registered_outside_staging's own sanity check), so the
    CORSMiddleware FastAPI already built for server.app at import time must carry exactly
    main's own allow_origins/allow_origin_regex values -- no staging-only addition at all."""
    assert server.APP_ENV != "staging"
    kwargs = get_cors_kwargs()
    assert kwargs["allow_origins"] == ["https://neet-ai-jet.vercel.app", "https://neet-ai.com", "https://www.neet-ai.com"]
    assert kwargs["allow_origin_regex"] == _MAIN_ALLOW_ORIGIN_REGEX


def test_staging_origins_rejected_in_production_mode():
    """None of the staging-only origins are allowed when this process's own APP_ENV is
    production -- a real preflight from each one still fails exactly like the reported bug."""
    client = TestClient(server.app)
    for origin in _STAGING_ONLY_ORIGINS:
        resp = _preflight(client, origin)
        assert resp.status_code == 400, (origin, resp.status_code, resp.text)
        assert "origin" in resp.text.lower(), (origin, resp.text)
        assert "access-control-allow-origin" not in {h.lower() for h in resp.headers}, (origin, dict(resp.headers))


def test_staging_origins_and_headers_allowed_in_staging_mode():
    """End-to-end, in a fresh process with APP_ENV=staging: a real preflight (OPTIONS) from
    every staging-only origin, carrying Authorization/Content-Type/X-Device-Id, is allowed on
    every endpoint the original bug report named."""
    script = """
import server
from fastapi.testclient import TestClient

client = TestClient(server.app)
paths = {paths!r}
origins = {origins!r}
req_headers = {headers!r}

failures = []
for path in paths:
    for origin in origins:
        resp = client.options(path, headers={{
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": req_headers,
        }})
        if resp.status_code != 200 or resp.headers.get("access-control-allow-origin") != origin:
            failures.append((path, origin, resp.status_code, resp.text))

assert not failures, failures
print("STAGING_CORS_OK")
""".format(paths=_BUG_REPORT_PATHS, origins=_STAGING_ONLY_ORIGINS, headers=_CORS_PREFLIGHT_HEADERS)
    env = dict(os.environ)
    env.update({
        "APP_ENV": "staging",
        "OPENAI_KEY": "test-dummy-key",  # pragma: allowlist secret
        "QWEN_API_KEY": "test-dummy-key",  # pragma: allowlist secret
        "GEMINI_API_KEY": "test-dummy-key",  # pragma: allowlist secret
        "DEEPSEEK_KEY": "test-dummy-key",  # pragma: allowlist secret
        "SUPABASE_URL": "https://test-dummy.supabase.co",
        "SUPABASE_KEY": "test-dummy-anon-key",  # pragma: allowlist secret
        "SUPABASE_SERVICE_KEY": "test-dummy-service-key",  # pragma: allowlist secret
        "ADMIN_PASSWORD": "test-dummy-admin-password",  # pragma: allowlist secret
    })
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT, capture_output=True, text=True, env=env,
    )
    assert "STAGING_CORS_OK" in result.stdout, (
        f"stdout={result.stdout!r}\nstderr={result.stderr[-4000:]!r}"
    )


def _vercel_csp_connect_src_values():
    """Returns a {source: set(connect-src URLs)} map, one entry per header block in
    vercel.json -- order-independent, since the exact position of a new address in the
    space-separated connect-src string doesn't matter, only that every existing one is kept."""
    with open(os.path.join(REPO_ROOT, "vercel.json"), encoding="utf-8") as f:
        config = json.load(f)
    out = {}
    for block in config["headers"]:
        for header in block["headers"]:
            if header["key"] == "Content-Security-Policy":
                for directive in header["value"].split(";"):
                    directive = directive.strip()
                    if directive.startswith("connect-src "):
                        out[block["source"]] = set(directive.split()[1:])
    return out


def test_vercel_csp_connect_src_has_staging_and_keeps_production():
    for source, values in _vercel_csp_connect_src_values().items():
        # Every production address that was already there must still be there -- additive only.
        assert "'self'" in values, (source, values)
        assert "https://neet-ai-production.up.railway.app" in values, (source, values)
        assert "https://hvhnfttrfouajlyhvunq.supabase.co" in values, (source, values)
        assert "https://o4512124002762752.ingest.de.sentry.io" in values, (source, values)
        assert "https://dev.neet-ai.com" in values, (source, values)
        # The two new staging addresses from docs/staging.md / env-config.js.
        assert "https://neet-ai-staging-production.up.railway.app" in values, (source, values)
        assert "https://hyejyrvxkbvjecfapryj.supabase.co" in values, (source, values)


def test_robots_middleware_not_registered_outside_staging():
    # Sanity check: this test process's own APP_ENV really is the non-staging default, since
    # conftest.py never sets it -- otherwise the assertion below would be meaningless.
    assert server.APP_ENV != "staging"
    classes = [m.cls for m in server.app.user_middleware]
    assert server._StagingRobotsMiddleware not in classes


def test_robots_middleware_sets_header_when_mounted():
    """Unit-tests the middleware's own behavior directly (independent of whether APP_ENV wired
    it up), by mounting it on a throwaway app."""
    async def _ok(request):
        return PlainTextResponse("ok")

    dummy = Starlette(routes=[Route("/", _ok)])
    dummy.add_middleware(server._StagingRobotsMiddleware)
    resp = TestClient(dummy).get("/")
    assert resp.headers.get("x-robots-tag") == "noindex"


def test_health_ready_env_field_reflects_app_env():
    """/health/ready's `env` field reads the module-level APP_ENV dynamically on every call, so
    this can be checked by monkeypatching the already-imported module (unlike the middleware
    stack, which is fixed at import time)."""
    client = TestClient(server.app)
    saved_env = server.APP_ENV
    saved_cache = dict(server._health_ready_cache)
    try:
        # Pre-seed the cache so this never makes a real network call to Supabase.
        server._health_ready_cache["ok"] = True
        server._health_ready_cache["checked_at"] = time.monotonic()

        server.APP_ENV = "staging"
        resp = client.get("/health/ready")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "env": "staging", "fake_ai": False, "fake_embeddings": False}

        server.APP_ENV = "production"
        resp = client.get("/health/ready")
        assert resp.json() == {"status": "ok", "env": "production"}

        # The 503 branch carries the same fields.
        server._health_ready_cache["ok"] = False
        server._health_ready_cache["checked_at"] = time.monotonic()
        server.APP_ENV = "staging"
        resp = client.get("/health/ready")
        assert resp.status_code == 503
        assert resp.json() == {"status": "unavailable", "env": "staging", "fake_ai": False, "fake_embeddings": False}
    finally:
        server.APP_ENV = saved_env
        server._health_ready_cache.clear()
        server._health_ready_cache.update(saved_cache)


def test_app_env_staging_wires_up_noindex_and_health_env_in_a_fresh_process():
    """End-to-end: a fresh Python process that imports server.py with APP_ENV=staging actually
    gets both behaviors together, exactly as docs/staging.md describes them."""
    script = (
        "import sys, time; "
        "import server; "
        "from fastapi.testclient import TestClient; "
        "client = TestClient(server.app); "
        "server._health_ready_cache['ok'] = True; "
        "server._health_ready_cache['checked_at'] = time.monotonic(); "
        "resp = client.get('/health/ready'); "
        "assert resp.headers.get('x-robots-tag') == 'noindex', dict(resp.headers); "
        "assert resp.json() == {'status': 'ok', 'env': 'staging', 'fake_ai': False, 'fake_embeddings': False}, resp.json(); "
        "print('STAGING_MARKERS_OK')"
    )
    env = dict(os.environ)
    env.update({
        "APP_ENV": "staging",
        "OPENAI_KEY": "test-dummy-key",  # pragma: allowlist secret
        "QWEN_API_KEY": "test-dummy-key",  # pragma: allowlist secret
        "GEMINI_API_KEY": "test-dummy-key",  # pragma: allowlist secret
        "DEEPSEEK_KEY": "test-dummy-key",  # pragma: allowlist secret
        "SUPABASE_URL": "https://test-dummy.supabase.co",
        "SUPABASE_KEY": "test-dummy-anon-key",  # pragma: allowlist secret
        "SUPABASE_SERVICE_KEY": "test-dummy-service-key",  # pragma: allowlist secret
        "ADMIN_PASSWORD": "test-dummy-admin-password",  # pragma: allowlist secret
    })
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT, capture_output=True, text=True, env=env,
    )
    assert "STAGING_MARKERS_OK" in result.stdout, (
        f"stdout={result.stdout!r}\nstderr={result.stderr[-4000:]!r}"
    )


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
