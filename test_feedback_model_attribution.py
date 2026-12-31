"""Regression tests for the 2026-12-31 fix to response_feedback.model staying NULL on every real
vote (production: 7 rows, model null on all 7, text_source set on 5).

ROOT CAUSE (see the final report for the full write-up): _infer_feedback_model (server.py) only
ever had provider_usage_log to go on -- a best-effort GUESS, matched after the fact by user_id and
a +/-60s window around a client-stamped timestamp. That guess is structurally unreliable: (1) it
races log_provider_usage's own fire-and-forget asyncio.create_task write, with nothing guaranteeing
that write has landed in Supabase by the time a (fast) vote queries for it; (2) it can never work
at all for an answer served from the shared answer_cache (server.py's cache-hit branch returns
before any provider is ever called for that turn, and answer_cache itself has no provider/model
column); and (3) feedback_vote only even attempts the lookup when req.chat_id is already known
(chat.html's saveToSidebar() assigns a brand-new chat's chat_id only after its own /title round
trip + a direct Supabase insert complete) -- a vote on a fresh chat's very first exchange, cast
before that finishes, takes the text_source='client'/model=None branch by design, not by inference
failure. Any one of these permanently loses the model, since there is no backfill.

THE FIX: chat.html now stamps the provider that actually produced an answer directly onto the
saved AI message (server.py emits it as a new out-of-band stream trailer, ANSWER_MODEL_MARKER_PREFIX,
the same mechanism RUNNING_SUMMARY_MARKER_PREFIX/NCERT_SECTIONS_MARKER_PREFIX already use).
feedback_vote reads it straight off the student's own stored chats row (_feedback_text_from_chat),
sanitizes it against KNOWN_FEEDBACK_MODELS (a stored message is still something the student's own
browser can edit), and falls back to _infer_feedback_model's provider_usage_log guess only when the
stored message predates the marker (model is None there). This file tests that contract at the
feedback_vote/response_feedback level -- the chat.html decode side (decodeAnswerModelMarker) and
the admin page's "Unknown" rendering have their own JS tests
(test-chat-answer-model-marker.js / test-admin-feedback-model-column.js).

Checks:
1. A normal answer, a cached answer (model="cached"), a fallback-served answer, and an
   NCERT-quote-bearing answer -- all reduce to the same server-side contract once chat.html has
   already stamped the right value: whatever KNOWN_FEEDBACK_MODELS value sits on the rated
   message's own .model field is exactly what lands in the response_feedback insert.
2. A stale/forged model value the student's browser could have written onto their own stored chat
   (not in KNOWN_FEEDBACK_MODELS) is never inserted verbatim -- it is dropped to null and the
   nearest-row fallback is tried instead (which also comes back null here, since there is nothing
   in provider_usage_log to match).
3. A message saved before this feature existed (no .model field at all) still falls back to
   _infer_feedback_model, and that fallback still only matches a status="ok" provider_usage_log row
   (a "failed:..." row logged right next to it is never picked).
4. The POST to response_feedback goes out exactly the way production's real service-role key
   resolves to service_role (apikey alone, see the revert of the Authorization-header "fix" in
   ec5f4a9/f893100) -- never with a bearer token that would make current_user 'authenticated' and
   trip the response_feedback_guard_fields trigger's student-write guard -- and the payload's own
   model/text_source values always stay within the shape that trigger (and admin page) expect.
   (The trigger's actual Postgres behavior can't run offline; this checks the request server.py
   sends, which is as far as "under the existing guard trigger logic" goes without a real DB.)

Run with: python test_feedback_model_attribution.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx
import pytest
import server
from conftest import assert_no_new_check_failures
from fastapi.testclient import TestClient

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


UID = "aaaaaaaa-0000-4000-8000-00000000000a"
CHAT_ID = "bbbbbbbb-0000-4000-8000-00000000000b"
TOKENS = {"token-a": UID}


class FakeSupabase:
    """Routes exactly the calls feedback_vote's own path makes: GET /rest/v1/chats
    (_feedback_text_from_chat), GET /rest/v1/provider_usage_log (_infer_feedback_model's fallback),
    and POST /rest/v1/response_feedback (_feedback_write). `chat_messages` is the full messages
    array _feedback_text_from_chat will see for CHAT_ID; `usage_rows` is what a provider_usage_log
    query returns. Every response_feedback POST is captured in `inserts` for assertion."""

    def __init__(self, chat_messages=None, usage_rows=None):
        self.chat_messages = chat_messages or []
        self.usage_rows = usage_rows or []
        self.inserts = []
        self.admin_list_calls = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if path == "/auth/v1/user":
            authz = request.headers.get("authorization", "")
            uid = TOKENS.get(authz[7:]) if authz.lower().startswith("bearer ") else None
            return httpx.Response(200, json={"id": uid}) if uid else httpx.Response(401, json={})
        if path == "/rest/v1/chats" and method == "GET":
            return httpx.Response(200, json=[{"messages": self.chat_messages}])
        if path == "/rest/v1/provider_usage_log" and method == "GET":
            return httpx.Response(200, json=self.usage_rows)
        if path == "/rest/v1/response_feedback" and method == "GET":
            # admin_feedback_list fires this same GET four times concurrently (the main list query
            # plus three _feedback_count calls for the summary cards) -- every call's params are
            # kept, not just the last one to resolve, since asyncio.gather doesn't guarantee order.
            self.admin_list_calls.append(list(request.url.params.multi_items()))
            return httpx.Response(200, json=[], headers={"content-range": "0-0/0"})
        if path == "/rest/v1/response_feedback" and method == "POST":
            # Service-role-via-apikey-alone, never a bearer token (see check 4's own docstring) --
            # asserted here, not just assumed, since a regression here would silently make every
            # insert run AS the voting student instead of the server, under RLS.
            assert "authorization" not in {k.lower() for k in request.headers.keys()}, \
                "response_feedback POST must never carry an Authorization header (apikey-only service-role write)"
            body = json.loads(request.content)
            row = {"id": f"fb-{len(self.inserts) + 1}", **body}
            self.inserts.append(body)
            return httpx.Response(201, json=[row])
        return httpx.Response(404, json={"message": f"unhandled {method} {path}"})


def make_fake_supabase(chat_messages=None, usage_rows=None):
    fs = FakeSupabase(chat_messages, usage_rows)
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fs.handle))
    return fs


def ai_message(text="The answer is 42.", model=None, extra=None):
    msg = {"role": "ai", "text": text, "time": "2026-12-31T10:00:00.000Z"}
    if model is not None:
        msg["model"] = model
    if extra:
        msg.update(extra)
    return msg


def vote(rating="up", msg_index=1, chat_id=CHAT_ID):
    tc = TestClient(server.app)
    return tc.post(
        "/feedback",
        json={"rating": rating, "msg_index": msg_index, "chat_id": chat_id},
        headers={"Authorization": "Bearer token-a"},
    )


# ---------------- 1. model recorded for normal / cached / fallback / NCERT-quote answers ----------------

def test_normal_answer_model_recorded():
    print("\n# a normal answer's stamped model lands on the feedback row verbatim")
    fs = make_fake_supabase(chat_messages=[
        {"role": "user", "text": "why is the sky blue"},
        ai_message(model="deepseek-flash"),
    ])
    r = vote()
    check("vote succeeds", r.status_code == 200, r.text)
    check("model=deepseek-flash recorded", fs.inserts[0]["model"] == "deepseek-flash", fs.inserts[0])
    check("text_source=server (read from the saved chat, not the request body)", fs.inserts[0]["text_source"] == "server", fs.inserts[0])


def test_cached_answer_model_recorded():
    print("\n# a shared-answer-cache hit records the \"cached\" sentinel, not null and not a guess")
    fs = make_fake_supabase(chat_messages=[
        {"role": "user", "text": "define osmosis"},
        ai_message(model="cached"),
    ])
    r = vote()
    check("vote succeeds", r.status_code == 200, r.text)
    check("model=cached recorded", fs.inserts[0]["model"] == "cached", fs.inserts[0])


def test_fallback_answer_model_recorded():
    print("\n# a fallback-served answer (primary provider failed before any content) records the FALLBACK provider")
    fs = make_fake_supabase(chat_messages=[
        {"role": "user", "text": "explain mitosis"},
        ai_message(model="qwen-flash"),  # the fallback -- not the primary that failed before the first token
    ])
    r = vote()
    check("vote succeeds", r.status_code == 200, r.text)
    check("model=qwen-flash (the provider that actually answered) recorded", fs.inserts[0]["model"] == "qwen-flash", fs.inserts[0])


def test_ncert_quote_answer_model_recorded():
    print("\n# an answer carrying a \"From NCERT\" quote card is still just one generation call -- same model attribution")
    fs = make_fake_supabase(chat_messages=[
        {"role": "user", "text": "what is photosynthesis, quote NCERT"},
        ai_message(model="deepseek-flash", extra={"ncertQuotes": [{"quote": "...", "citation": "Class 11 Biology"}]}),
    ])
    r = vote()
    check("vote succeeds", r.status_code == 200, r.text)
    check("model=deepseek-flash recorded despite the extra ncertQuotes field", fs.inserts[0]["model"] == "deepseek-flash", fs.inserts[0])


# ---------------- 2. a forged/unrecognized client-reachable model value is never trusted ----------------

def test_unrecognized_model_value_dropped_to_null():
    print("\n# a model value the student's own browser could have written, not in KNOWN_FEEDBACK_MODELS, is stored as null")
    fs = make_fake_supabase(chat_messages=[
        {"role": "user", "text": "why is the sky blue"},
        ai_message(model="claude-opus-4"),  # never a real value this app's own code would write
    ])
    r = vote()
    check("vote still succeeds (rejecting the value doesn't fail the whole vote)", r.status_code == 200, r.text)
    check("forged model value is NOT inserted verbatim", fs.inserts[0]["model"] != "claude-opus-4", fs.inserts[0])
    check("falls back to null (nothing in provider_usage_log to match either)", fs.inserts[0]["model"] is None, fs.inserts[0])


def test_sanitize_feedback_model_directly():
    print("\n# _sanitize_feedback_model: unit-level allowlist check")
    for good in sorted(server.KNOWN_FEEDBACK_MODELS):
        check(f"{good!r} passes", server._sanitize_feedback_model(good) == good)
    for bad in ["claude-opus-4", "DeepSeek-Flash", "", None, 123, ["deepseek-flash"]]:
        check(f"{bad!r} is rejected to None", server._sanitize_feedback_model(bad) is None)


# ---------------- 3. pre-marker message (no .model at all) falls back to provider_usage_log ----------------

def test_missing_model_field_falls_back_to_inference():
    print("\n# a message saved before this feature (no .model field) falls back to the nearest-row guess")
    fs = make_fake_supabase(
        chat_messages=[
            {"role": "user", "text": "why is the sky blue"},
            ai_message(),  # no "model" key at all -- the old shape
        ],
        usage_rows=[
            {"provider": "deepseek-flash", "created_at": "2026-12-31T10:00:05+00:00", "status": "ok"},
        ],
    )
    r = vote()
    check("vote succeeds", r.status_code == 200, r.text)
    check("falls back to the inferred provider", fs.inserts[0]["model"] == "deepseek-flash", fs.inserts[0])


def test_inference_fallback_ignores_failed_rows():
    print("\n# the inference fallback still only trusts status=\"ok\" rows -- a failed attempt logged right next to the real one is never picked")
    fs = make_fake_supabase(
        chat_messages=[
            {"role": "user", "text": "why is the sky blue"},
            ai_message(),
        ],
        usage_rows=[
            {"provider": "qwen-flash", "created_at": "2026-12-31T10:00:01+00:00", "status": "failed:TimeoutError"},
            {"provider": "deepseek-flash", "created_at": "2026-12-31T10:00:08+00:00", "status": "ok"},
        ],
    )
    r = vote()
    check("vote succeeds", r.status_code == 200, r.text)
    check("the failed (closer-in-time) row is skipped; the real ok row is used", fs.inserts[0]["model"] == "deepseek-flash", fs.inserts[0])


# ---------------- 4. the insert request itself stays within the guard trigger's expected shape ----------------

def test_insert_never_carries_an_authorization_header():
    print("\n# response_feedback POST is apikey-only (service-role), asserted inside FakeSupabase.handle itself")
    fs = make_fake_supabase(chat_messages=[
        {"role": "user", "text": "q"},
        ai_message(model="qwen-flash"),
    ])
    r = vote()
    check("vote succeeds (the assertion inside the fake handler didn't raise)", r.status_code == 200, r.text)
    check("exactly one insert happened", len(fs.inserts) == 1, fs.inserts)


def test_insert_payload_model_and_text_source_always_in_allowed_shape():
    print("\n# every insert's model/text_source stay within what the guard trigger / admin page expect")
    cases = [
        ([{"role": "user", "text": "q"}, ai_message(model="gemini-3.5-flash-lite")], None),
        ([{"role": "user", "text": "q"}, ai_message(model="not-a-real-model")], None),
        ([{"role": "user", "text": "q"}, ai_message()], []),
    ]
    for chat_messages, usage_rows in cases:
        fs = make_fake_supabase(chat_messages=chat_messages, usage_rows=usage_rows)
        r = vote()
        check("vote succeeds", r.status_code == 200, r.text)
        row = fs.inserts[0]
        check("model is null or a known value", row["model"] is None or row["model"] in server.KNOWN_FEEDBACK_MODELS, row)
        check("text_source is 'server' or 'client'", row["text_source"] in ("server", "client"), row)


def test_client_fallback_path_unaffected_when_chat_row_missing():
    print("\n# no chat_id at all still takes the pre-existing client-text fallback, model stays null, no crash")
    fs = make_fake_supabase()
    tc = TestClient(server.app)
    r = tc.post(
        "/feedback",
        json={"rating": "up", "msg_index": 1, "chat_id": None, "question_text": "q", "answer_text": "a"},
        headers={"Authorization": "Bearer token-a"},
    )
    check("vote succeeds", r.status_code == 200, r.text)
    check("text_source=client", fs.inserts[0]["text_source"] == "client", fs.inserts[0])
    check("model=null", fs.inserts[0]["model"] is None, fs.inserts[0])


# ---------------- 5. admin Feedback review's new model filter ----------------

def test_admin_feedback_list_model_filter_sends_eq_filter():
    print("\n# GET /admin/feedback?model=qwen-flash sends an eq. filter through to PostgREST")
    saved = server.ADMIN_PASSWORD
    server.ADMIN_PASSWORD = "test-admin-key"  # pragma: allowlist secret
    server._admin_login_attempts.clear()
    try:
        fs = make_fake_supabase()
        tc = TestClient(server.app)
        r = tc.get("/admin/feedback?rating=all&reviewed=all&model=qwen-flash", headers={"X-Admin-Key": "test-admin-key"})
        check("200", r.status_code == 200, r.text)
        check("model=eq.qwen-flash was sent", any(("model", "eq.qwen-flash") in params for params in fs.admin_list_calls), fs.admin_list_calls)
    finally:
        server.ADMIN_PASSWORD = saved
        server._admin_login_attempts.clear()


def test_admin_feedback_list_model_unknown_filters_is_null():
    print("\n# GET /admin/feedback?model=unknown filters on model IS NULL, not the literal string \"unknown\"")
    saved = server.ADMIN_PASSWORD
    server.ADMIN_PASSWORD = "test-admin-key"  # pragma: allowlist secret
    server._admin_login_attempts.clear()
    try:
        fs = make_fake_supabase()
        tc = TestClient(server.app)
        r = tc.get("/admin/feedback?rating=all&reviewed=all&model=unknown", headers={"X-Admin-Key": "test-admin-key"})
        check("200", r.status_code == 200, r.text)
        check("model=is.null was sent", any(("model", "is.null") in params for params in fs.admin_list_calls), fs.admin_list_calls)
    finally:
        server.ADMIN_PASSWORD = saved
        server._admin_login_attempts.clear()


def test_admin_feedback_list_rejects_unknown_model_value():
    print("\n# GET /admin/feedback?model=<garbage> is rejected, not silently ignored")
    saved = server.ADMIN_PASSWORD
    server.ADMIN_PASSWORD = "test-admin-key"  # pragma: allowlist secret
    server._admin_login_attempts.clear()
    try:
        make_fake_supabase()
        tc = TestClient(server.app)
        r = tc.get("/admin/feedback?model=not-a-real-model", headers={"X-Admin-Key": "test-admin-key"})
        check("400", r.status_code == 400, r.text)
    finally:
        server.ADMIN_PASSWORD = saved
        server._admin_login_attempts.clear()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_normal_answer_model_recorded()
    test_cached_answer_model_recorded()
    test_fallback_answer_model_recorded()
    test_ncert_quote_answer_model_recorded()
    test_unrecognized_model_value_dropped_to_null()
    test_sanitize_feedback_model_directly()
    test_missing_model_field_falls_back_to_inference()
    test_inference_fallback_ignores_failed_rows()
    test_insert_never_carries_an_authorization_header()
    test_insert_payload_model_and_text_source_always_in_allowed_shape()
    test_client_fallback_path_unaffected_when_chat_row_missing()
    test_admin_feedback_list_model_filter_sends_eq_filter()
    test_admin_feedback_list_model_unknown_filters_is_null()
    test_admin_feedback_list_rejects_unknown_model_value()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
