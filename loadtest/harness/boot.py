"""Launches the real server.py app, patched from the outside (never editing server.py) so every
outbound call it makes -- Supabase, DeepSeek, Qwen, OpenAI embeddings, Gemini -- lands on a local
fake instead of the real network. Single source of truth for that patching, imported both by the
single-worker run (`python boot.py`, mirrors `python server.py`) and by the multi-worker run
(`uvicorn boot:app --workers N`, which re-imports this module fresh in every worker process).

Required env vars (set by run_step.py before this process starts):
  FAKE_SUPABASE_PORT, FAKE_LLM_PORT
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))  # loadtest/harness
_SERVER_DIR = os.path.dirname(os.path.dirname(_HERE))  # worktree root, where server.py lives

SUPABASE_PORT = os.environ["FAKE_SUPABASE_PORT"]
LLM_PORT = os.environ["FAKE_LLM_PORT"]
FAKE_SUPABASE_URL = f"http://127.0.0.1:{SUPABASE_PORT}"
FAKE_LLM_URL = f"http://127.0.0.1:{LLM_PORT}"

# ---- Dummy credentials + Supabase URL, so server.py's module-level client construction never
# tries to reach a real provider or raises for a missing key. Real values are never used,
# never logged. os.environ.setdefault: a real .env has none of these in this worktree, but this
# is harmless either way.
os.environ.setdefault("SUPABASE_URL", FAKE_SUPABASE_URL)
os.environ.setdefault("SUPABASE_KEY", "loadtest-anon-key")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "loadtest-service-key")
os.environ.setdefault("DEEPSEEK_KEY", "loadtest-deepseek-key")
os.environ.setdefault("QWEN_API_KEY", "loadtest-qwen-key")
os.environ.setdefault("GEMINI_API_KEY", "loadtest-gemini-key")
os.environ.setdefault("OPENAI_KEY", "loadtest-openai-key")
os.environ.setdefault("ADMIN_PASSWORD", "loadtest-admin-password")
os.environ.setdefault("ENABLE_DOCS", "0")
# Sentry/Telegram stay unset -> both already documented as safe no-ops in server.py when unset.

# ---- Patch anthropic/openai client constructors BEFORE server.py imports and calls them, so
# every one of its hardcoded real base_urls (api.deepseek.com, dashscope-intl.aliyuncs.com) is
# overridden to the local fake instead. google-genai is patched the same way as a defense-in-depth
# measure even though this test's traffic never attaches images (see fake_llm.py's own comment).
import anthropic
import openai
from google import genai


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

_RealGenaiClient = genai.Client


def _patched_genai_client(*args, **kwargs):
    kwargs["http_options"] = {"base_url": FAKE_LLM_URL}
    return _RealGenaiClient(*args, **kwargs)


genai.Client = _patched_genai_client

# ---- Now import the real app, with every client it builds at module scope already patched.
sys.path.insert(0, _SERVER_DIR)
import server as _server_module  # noqa: E402

app = _server_module.app

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port, proxy_headers=False)
