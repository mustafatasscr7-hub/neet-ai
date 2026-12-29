"""Shared outbound HTTP connection-pool settings (Change A of the Stage 2 cost-cutting pass).

Stage 2 loadtest (100 concurrent students) measured real traffic peaking around 170 concurrent
outbound calls, well above the old 100-connection keepalive ceiling on the shared Supabase
client -- most calls were opening a brand new TCP+TLS connection instead of reusing one already
in the pool. _SUPABASE_POOL_LIMITS/_GEMINI_ASYNC_POOL_LIMITS are named module-level constants
(not inlined at their one use site) specifically so this test can assert on the configured values
without running the real lifespan (which makes a real startup network call) or reaching into
httpx/httpcore private internals.

Checks:
1. The shared Supabase client's pool: max_keepalive_connections now equals max_connections (300,
   unchanged), and keepalive_expiry is 60s (was 30s).
2. The Gemini async client gets the same fix via http_options.async_client_args, since the
   google-genai SDK otherwise falls back to httpx's bare defaults (max_connections=100,
   max_keepalive_connections=20, keepalive_expiry=5s) when no http_options are given at all.
3. openai_async_client/qwen_async_client/deepseek_async_client are deliberately left on their
   SDK's own defaults (max_connections=1000, max_keepalive_connections=100) -- no http_client
   override -- since that keepalive count alone already covers Stage 2's 100-concurrent-student
   peak; this just pins down that no http_client was introduced for them, so a future change
   can't silently reintroduce one without updating this test.

Run with: python test_connection_pool_limits.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


def test_supabase_pool_limits():
    print("\n# [1] shared Supabase client: max_keepalive_connections==max_connections, keepalive_expiry=60s")
    limits = server._SUPABASE_POOL_LIMITS
    check("max_connections is 300 (unchanged)", limits.max_connections == 300, limits.max_connections)
    check("max_keepalive_connections now equals max_connections (was 100)", limits.max_keepalive_connections == limits.max_connections == 300, limits.max_keepalive_connections)
    check("keepalive_expiry is now 60s (was 30s)", limits.keepalive_expiry == 60, limits.keepalive_expiry)


def test_gemini_pool_limits_fix_the_same_gap():
    print("\n# [2] the Gemini async client gets the same fix via http_options.async_client_args")
    limits = server._GEMINI_ASYNC_POOL_LIMITS
    check("max_connections is 300", limits.max_connections == 300, limits.max_connections)
    check("max_keepalive_connections equals max_connections", limits.max_keepalive_connections == 300, limits.max_keepalive_connections)
    check("keepalive_expiry is 60s", limits.keepalive_expiry == 60, limits.keepalive_expiry)
    check("gemini_client was actually built with these limits",
          server.gemini_client._api_client._http_options.async_client_args.get("limits") is limits,
          server.gemini_client._api_client._http_options.async_client_args)


def test_llm_provider_clients_left_on_sdk_defaults():
    print("\n# [3] openai/qwen/deepseek clients: no custom http_client was introduced for them")
    import openai
    import anthropic
    check("openai_async_client has no custom http_client (uses the SDK's own pool)",
          type(server.openai_async_client._client).__name__ == "AsyncHttpxClientWrapper", type(server.openai_async_client._client).__name__)
    check("qwen_async_client has no custom http_client either (same openai.AsyncOpenAI SDK)",
          type(server.qwen_async_client._client).__name__ == "AsyncHttpxClientWrapper", type(server.qwen_async_client._client).__name__)
    check("deepseek_async_client has no custom http_client either (anthropic.AsyncAnthropic SDK)",
          type(server.deepseek_async_client._client).__name__ == "AsyncHttpxClientWrapper", type(server.deepseek_async_client._client).__name__)
    # These are the SDKs' own DEFAULT_CONNECTION_LIMITS, confirmed directly rather than assumed --
    # see openai._constants/anthropic._constants. Not server.py's own setting, just documenting
    # why no override was added (see _SUPABASE_POOL_LIMITS's own comment).
    check("openai's own default keepalive count (100) already covers Stage 2's 100-student peak",
          openai._constants.DEFAULT_CONNECTION_LIMITS.max_keepalive_connections == 100,
          openai._constants.DEFAULT_CONNECTION_LIMITS.max_keepalive_connections)
    check("anthropic's own default keepalive count (100) already covers Stage 2's 100-student peak",
          anthropic._constants.DEFAULT_CONNECTION_LIMITS.max_keepalive_connections == 100,
          anthropic._constants.DEFAULT_CONNECTION_LIMITS.max_keepalive_connections)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_supabase_pool_limits()
    test_gemini_pool_limits_fix_the_same_gap()
    test_llm_provider_clients_left_on_sdk_defaults()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
