"""uvicorn entrypoint for the /chat load test: `python -m uvicorn tools.loadtest.app:app ...`.

Imports the REAL server.py (never edited) with every outbound provider/Supabase call redirected
to a local fake, and dummy credentials so server.py's module-level client construction never
raises or touches the network. Re-run fresh in every worker process under `--workers N` (each
uvicorn worker is a real OS process that imports this module on its own), so the patching here
applies independently and identically to every one of them.

Required env vars (set by loadgen/orchestrate.py before this process starts):
  FAKE_SUPABASE_URL, FAKE_LLM_URL
Optional: LOADTEST_FIRST_TOKEN_MIN_MS/MAX_MS, LOADTEST_TOTAL_MIN_S/MAX_S, LOADTEST_FAILURE_RATE,
LOADTEST_LOOP_LOG_DIR, LOADTEST_SLOW_CALLBACK_MS -- read directly by fakes/fake_llm.py,
fakes/gemini_fakes.py and fakes/loop_monitor.py, not by this module.
"""
import os
import sys
from contextlib import asynccontextmanager

_HERE = os.path.dirname(os.path.abspath(__file__))          # tools/loadtest
_ROOT = os.path.dirname(os.path.dirname(_HERE))              # worktree root, where server.py lives
for p in (_ROOT, _HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

FAKE_SUPABASE_URL = os.environ["FAKE_SUPABASE_URL"]
FAKE_LLM_URL = os.environ["FAKE_LLM_URL"]

# ---- Dummy credentials + Supabase URL: real values are never read, never logged. setdefault
# only, so an operator's real .env (if this worktree somehow has one) is never silently overridden
# -- though in practice this worktree is a throwaway clone with no .env of its own.
os.environ.setdefault("SUPABASE_URL", FAKE_SUPABASE_URL)
os.environ.setdefault("SUPABASE_KEY", "loadtest-anon-key")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "loadtest-service-key")
os.environ.setdefault("DEEPSEEK_KEY", "loadtest-deepseek-key")
os.environ.setdefault("QWEN_API_KEY", "loadtest-qwen-key")
os.environ.setdefault("GEMINI_API_KEY", "loadtest-gemini-key")
os.environ.setdefault("OPENAI_KEY", "loadtest-openai-key")
os.environ.setdefault("ADMIN_PASSWORD", "loadtest-admin-password")
os.environ.setdefault("ENABLE_DOCS", "0")
# REDIS_URL, SENTRY_DSN, TELEGRAM_BOT_TOKEN/CHAT_ID stay unset -- all three already documented in
# server.py as safe no-ops/in-memory-fallbacks when unset; this harness never sets them.

# ---- Patch the anthropic/openai SDK CLASSES before server.py constructs its module-level
# clients from them, so every hardcoded real base_url in server.py (api.deepseek.com,
# dashscope-intl.aliyuncs.com) is redirected to the local fake_llm server instead. This is the
# same technique test suites use to redirect an SDK without editing the module that calls it.
import anthropic
import openai


def _force_base_url(real_cls, new_base_url):
    class _Patched(real_cls):
        def __init__(self, *args, **kwargs):
            kwargs["base_url"] = new_base_url
            super().__init__(*args, **kwargs)
    return _Patched


anthropic.Anthropic = _force_base_url(anthropic.Anthropic, FAKE_LLM_URL)
anthropic.AsyncAnthropic = _force_base_url(anthropic.AsyncAnthropic, FAKE_LLM_URL)
openai.OpenAI = _force_base_url(openai.OpenAI, FAKE_LLM_URL)
openai.AsyncOpenAI = _force_base_url(openai.AsyncOpenAI, FAKE_LLM_URL)

# ---- Now import the real app. Every client server.py builds at module scope is already patched.
import server as _server_module  # noqa: E402

from fakes import gemini_fakes, loop_monitor  # noqa: E402

gemini_fakes.install(_server_module)

# loop_monitor.install() needs a RUNNING event loop (not just an existing one) to call
# loop.set_debug/slow_callback_duration on the loop uvicorn is actually about to serve requests
# on -- the real server.py lifespan hasn't run yet at plain import time, so it's called from a
# wrapper lifespan instead, same "patch app.router.lifespan_context, don't touch anything before
# uvicorn's own loop exists" pattern this project has used before for test harnesses.
_real_lifespan = _server_module.app.router.lifespan_context


@asynccontextmanager
async def _lifespan_with_loop_monitor(app):
    loop_monitor.install()
    async with _real_lifespan(app) as state:
        yield state


_server_module.app.router.lifespan_context = _lifespan_with_loop_monitor

app = _server_module.app
