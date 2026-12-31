"""Generic lazy-construction proxy for an SDK client whose CONSTRUCTOR itself is slow --
confirmed live during the 2026-12-31 cold-startup-time investigation: anthropic.Anthropic/
AsyncAnthropic, openai.OpenAI/AsyncOpenAI and google.genai.Client each cost several hundred ms to
~1.4s PER CALL to construct, independent of whether their package is already imported and cached
(repeated calls in the same process cost the same, so this isn't an import-caching artifact).

Defers that cost from module-import time -- what uvicorn's multi-worker healthcheck actually
measures, since a cold `import server` runs synchronously and can starve the background pong
thread of the GIL for the whole duration (see server.py's own timeout_worker_healthcheck comment)
-- to first real use, with the proxy object's own identity fixed from the moment it's created.
Every existing call site keeps working completely unchanged (`some_client.chat.completions.
create(...)`, `await some_client.aclose()`, etc.), since any attribute access that isn't already
on the proxy itself (there are none besides the two slots below) transparently builds the real
client once, then delegates. A caller that explicitly needs to force construction early (e.g. a
startup warm-up, so the cost lands there instead of on a real student's first request) can call
._ensure() directly.
"""


class LazyClient:
    __slots__ = ("_factory", "_instance")

    def __init__(self, factory):
        self._factory = factory
        self._instance = None

    def _ensure(self):
        if self._instance is None:
            self._instance = self._factory()
        return self._instance

    def __getattr__(self, name):
        return getattr(self._ensure(), name)
