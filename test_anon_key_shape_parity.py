"""Regression test for the sb_publishable key migration: anon_headers()/ANON_HEADERS (and every
call site that now goes through them -- see [[anon_headers]] in server.py) must build the exact
same headers whether SUPABASE_KEY holds the legacy anon JWT shape or the new sb_publishable_...
shape. The helper never parses or branches on the key's shape, so behavior is identical in
production today (while Railway's SUPABASE_KEY is still the legacy JWT) and after the Railway
variable is switched to the publishable key -- this test is what proves that, rather than relying
on inspection. service_headers() (the pre-existing sb_secret_ counterpart) is checked the same
way for consistency.

Run with: python -m pytest test_anon_key_shape_parity.py
(conftest.py sets dummy SUPABASE_KEY/SUPABASE_URL/etc before server.py is imported)
"""
import server

LEGACY_JWT_SHAPE = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJyb2xlIjoiYW5vbiJ9.sig"  # pragma: allowlist secret -- fake test JWT, not a real credential
PUBLISHABLE_SHAPE = "sb_publishable_MhYQksUcHaJur_Yzf5Dj2w_GNPUisxB"  # pragma: allowlist secret -- publishable key, public by design

LEGACY_SERVICE_JWT_SHAPE = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig"  # pragma: allowlist secret -- fake test JWT, not a real credential
SECRET_SHAPE = "sb_secret_abcDEF123"  # pragma: allowlist secret -- fake test value, not a real credential


def test_anon_headers_identical_for_legacy_jwt_and_publishable_key(monkeypatch):
    for shape in (LEGACY_JWT_SHAPE, PUBLISHABLE_SHAPE):
        monkeypatch.setattr(server, "SUPABASE_KEY", shape)
        headers = server.anon_headers()
        assert headers == {"apikey": shape}
        assert "Authorization" not in headers


def test_anon_headers_merges_extra_without_ever_adding_authorization(monkeypatch):
    for shape in (LEGACY_JWT_SHAPE, PUBLISHABLE_SHAPE):
        monkeypatch.setattr(server, "SUPABASE_KEY", shape)
        headers = server.anon_headers({"Content-Type": "application/json"})
        assert headers == {"apikey": shape, "Content-Type": "application/json"}
        assert "Authorization" not in headers


def test_service_headers_identical_for_legacy_jwt_and_secret_key(monkeypatch):
    # service_headers() predates this migration (sb_secret_ already shipped) -- confirmed here
    # too so the two helpers stay provably consistent with each other.
    for shape in (LEGACY_SERVICE_JWT_SHAPE, SECRET_SHAPE):
        monkeypatch.setattr(server, "SUPABASE_SERVICE_KEY", shape)
        headers = server.service_headers()
        assert headers == {"apikey": shape, "Content-Type": "application/json"}
        assert "Authorization" not in headers


def test_rpc_call_sites_use_the_shape_agnostic_helper():
    # _diagram_exists_for and _diagram_match_rows build their headers via anon_headers() rather
    # than a hand-rolled dict -- a regression that reintroduces a literal
    # {"apikey": ..., "Authorization": f"Bearer {SUPABASE_KEY}"} dict would fail this by reading
    # the function's own source, not just its behavior with today's dummy key.
    import inspect
    for fn in (server._diagram_exists_for, server._diagram_match_rows):
        src = inspect.getsource(fn)
        assert "anon_headers(" in src
        assert "Bearer {SUPABASE_KEY}" not in src


if __name__ == "__main__":
    print("monkeypatch-dependent tests: run via pytest -- python -m pytest test_anon_key_shape_parity.py")
