"""Shared pytest setup for the whole test_*.py suite.

Every test file already mocks Supabase itself (httpx.MockTransport, see each file's own
FakeSupabase/handle()) and never needs a real key for its own test logic -- the only reason
importing server.py used to require a real .env at all is that it builds its provider clients
(openai.AsyncOpenAI, etc.) and calls load_dotenv() at module load time, and those constructors
raise on a missing/empty key.

Plain assignment (not os.environ.setdefault), so these dummy values always win over a real local
.env, even if one happens to exist on this machine: the suite must never run against production
credentials, and must never need them to simply import server.py. conftest.py runs before pytest
imports any test module, so this is in place before server.py's own load_dotenv() call (which
defaults to override=False, so it leaves an already-set variable alone) ever runs.
"""
import os

os.environ["OPENAI_KEY"] = "test-dummy-key"  # pragma: allowlist secret
os.environ["QWEN_API_KEY"] = "test-dummy-key"  # pragma: allowlist secret
os.environ["GEMINI_API_KEY"] = "test-dummy-key"  # pragma: allowlist secret
os.environ["DEEPSEEK_KEY"] = "test-dummy-key"  # pragma: allowlist secret
os.environ["SUPABASE_URL"] = "https://test-dummy.supabase.co"
os.environ["SUPABASE_KEY"] = "test-dummy-anon-key"  # pragma: allowlist secret
# Deliberately a DIFFERENT dummy string from SUPABASE_KEY above: server.py's /account/delete
# refuses to run at all when SUPABASE_SERVICE_KEY == SUPABASE_KEY (its own fallback for an
# unset service key, there specifically to avoid a half-deleted account under RLS) -- a real
# local .env already has two distinct keys, so this only needs matching here.
os.environ["SUPABASE_SERVICE_KEY"] = "test-dummy-service-key"  # pragma: allowlist secret
os.environ["ADMIN_PASSWORD"] = "test-dummy-admin-password"  # pragma: allowlist secret

import pytest


@pytest.fixture(autouse=True)
def _clear_analytics_queue():
    """server.py's answer_cache_log/ncert_retrieval_log writes share one module-level in-memory
    queue (_analytics_queue), flushed in batches rather than one POST per row -- see
    _analytics_enqueue's own comment. That queue is real cross-test shared state: a test that
    enqueues a row and never flushes it (or whose flush raises before draining) would otherwise
    leak that row into whichever test runs next in the same pytest session, silently corrupting
    an unrelated test's own "exactly one row was logged" assertion. Cleared both before and after
    every test, every file, regardless of whether that file even imports server.py's internals
    directly -- cheap and import-safe, since conftest.py has already set the dummy env vars
    server.py's module-level client construction needs by the time any test (or this fixture)
    runs."""
    import server
    server._analytics_queue.clear()
    yield
    server._analytics_queue.clear()


def read_chat_html_combined(base_dir=None):
    """Reads chat.html and splices chat.app.js/chat.app.css's content back in at the exact tag
    positions that replaced them (see tools/extract_chat_inline.py), so a marker/substring check
    written back when that code was still inline keeps finding the same text, in the same order,
    as a plain read of chat.html used to return. Python counterpart of test-html-helpers.js's
    readChatHtmlCombined, for the handful of test_*.py files that check chat.html's own content
    rather than server.py's."""
    base_dir = base_dir or os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(base_dir, "chat.html"), encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(base_dir, "chat.app.js"), encoding="utf-8") as f:
        js = f.read()
    with open(os.path.join(base_dir, "chat.app.css"), encoding="utf-8") as f:
        css = f.read()
    script_tag = '<script src="/chat.app.js"></script>'
    style_tag = '<link rel="stylesheet" href="/chat.app.css">'
    assert script_tag in html, "chat.html no longer has the chat.app.js reference -- did it move or get renamed?"
    assert style_tag in html, "chat.html no longer has the chat.app.css reference -- did it move or get renamed?"
    html = html.replace(script_tag, f"<script>\n{js}</script>")
    html = html.replace(style_tag, f"<style>\n{css}</style>")
    return html


def assert_no_new_check_failures(failed_list, before_count):
    """Each test_*.py file's own check(label, condition, ...) helper never raises -- it only
    appends to that file's module-level _failed list and prints "FAIL: ...", so python
    test_X.py's __main__ can run every check in a test and report a full summary at the end
    instead of stopping at the first miss. Plain pytest has no way to see that -- call this from
    a fixture's teardown (after capturing before_count = len(_failed) at setup time) so a real
    check() failure still fails the pytest test, instead of silently reporting it as passed."""
    new = failed_list[before_count:]
    if new:
        pytest.fail(f"{len(new)} check() failure(s): {new}")
