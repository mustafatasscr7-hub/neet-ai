"""Regression test for the /chat 413 fix: a student attaching a PDF used to get stuck on a
permanent loader with no message on some non-2xx /chat responses (see chat.html's retry-stacking
bug fixed alongside this). Two things changed in server.py:

1. _send_413 (the raw request-body size cap, enforced by _BodySizeLimitMiddleware before any route
   or Pydantic parsing ever runs) used to send `{"detail": "Request body too large (max N MB)."}`
   -- a bare string. Every OTHER 413 this app returns (validate_doubt_length's too-long doubt,
   validate_pdf_limits' oversized/unreadable PDF) nests detail as an OBJECT with a "message" field
   plus the numbers that produced it. chat.html's error handling reads `response.json().detail` and
   expects an object; a bare string fell through its PDF-limit branch and rendered a garbled
   "This PDF exceeds your plan's limit ( MB /  pages)." instead of a real message. _send_413 now
   returns the same object shape, plus max_file_mb (the raw-body cap translated back to the
   decoded-file size a student's file picker shows, undoing base64's ~4/3 inflation) so chat.html
   can say "use a file under N MB" in terms that match what the student actually picked.

2. /chat's own per-route body-size cap (_BODY_SIZE_OVERRIDES["/chat"], sized for the largest
   PDF_LIMITS tier's 20MB decoded ceiling) is confirmed still 28MB raw, and still only trips for a
   request that's genuinely over it -- a request just under the cap reaches the real route instead.

This test is pure ASGI-level (no TestClient/network, no auth/Supabase/model dependency -- same
"never read when the header already proves oversized" class of test as
test_security_hardening.py's test_body_middleware_asgi_level), so it needs no .env and makes no
real call to anything.

Run with: .venv/Scripts/python.exe test_chat_body_size_limit.py
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server

import pytest
from conftest import assert_no_new_check_failures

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
    """Same pytest-visibility gap as test_answer_quality_fixes.py/test_no_service_key_bearer.py --
    without this, pytest reports every test_* function here as PASSED regardless of what
    check() recorded, since none of them use a bare assert."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


CHAT_MAX_BYTES = server._max_body_bytes_for_path("/chat")


async def _run_declared_length(path, declared_bytes):
    """Simulates a client that sends an honest Content-Length header for `declared_bytes` and
    then actually streams that many bytes -- exercises both of _BodySizeLimitMiddleware's checks
    (the cheap declared-length rejection, and the real byte-counting one) for a request that's
    genuinely under the cap, not just one that lies about a small Content-Length."""
    inner_app_called = {"v": False}

    async def dummy_app(scope, receive, send):
        inner_app_called["v"] = True
        # Drain the body like a real route handler (FastAPI/Starlette) would, so the "under the
        # cap" case actually proves every byte got through, not just that the first chunk did.
        while True:
            msg = await receive()
            if not msg.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    sent = []

    async def send(msg):
        sent.append(msg)

    chunk_size = 512 * 1024
    chunks = [b"x" * chunk_size for _ in range(declared_bytes // chunk_size)]
    remainder = declared_bytes % chunk_size
    if remainder:
        chunks.append(b"x" * remainder)
    idx = 0

    async def receive():
        nonlocal idx
        if idx >= len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        body = chunks[idx]
        idx += 1
        return {"type": "http.request", "body": body, "more_body": idx < len(chunks)}

    mw = server._BodySizeLimitMiddleware(dummy_app)
    scope = {"type": "http", "method": "POST", "path": path,
              "headers": [(b"content-length", str(declared_bytes).encode())]}
    await mw(scope, receive, send)
    return sent, inner_app_called["v"]


def test_chat_oversize_returns_clear_413():
    print("\n# /chat: a request over its 28MB raw-body cap -> 413 with a clear, structured JSON body")
    oversized = CHAT_MAX_BYTES + (1024 * 1024)  # 1MB over the cap
    sent, inner_called = asyncio.run(_run_declared_length("/chat", oversized))
    check("rejected with 413", sent and sent[0]["status"] == 413, str(sent[:1]))
    check("the route handler is never invoked for an oversized declared Content-Length", inner_called is False)

    body = json.loads(sent[1]["body"]) if len(sent) > 1 else {}
    detail = body.get("detail")
    check("detail is an object, not a bare string (chat.html's response.json().detail expects an object)",
          isinstance(detail, dict), body)
    if isinstance(detail, dict):
        check("detail carries a human-readable message", isinstance(detail.get("message"), str) and "too large" in detail["message"].lower(), detail)
        check("detail.max_mb is the real configured cap for /chat (28)", detail.get("max_mb") == 28, detail)
        check("detail.request_too_large marks this as the raw-body-cap case (distinct from a PDF-plan-limit 413)",
              detail.get("request_too_large") is True, detail)
        check("detail.max_file_mb is the decoded-file-size equivalent (undoes base64's ~4/3 inflation), not the raw wire cap",
              detail.get("max_file_mb") == (CHAT_MAX_BYTES * 3 // 4) // (1024 * 1024), detail)
        check("max_file_mb is meaningfully smaller than max_mb (otherwise the message would overstate what file size is actually safe)",
              detail.get("max_file_mb", 0) < detail.get("max_mb", 0), detail)


def test_chat_just_under_cap_passes_through():
    print("\n# /chat: a request just under the 28MB cap is NOT rejected by the body-size middleware")
    just_under = CHAT_MAX_BYTES - (64 * 1024)
    sent, inner_called = asyncio.run(_run_declared_length("/chat", just_under))
    check("not rejected with 413", sent and sent[0]["status"] != 413, str(sent[:1]))
    check("reaches the real route handler (the body-size override, not the 1MB default, governs /chat)", inner_called is True)


def test_other_413_shapes_already_match_this_object_shape():
    print("\n# validate_doubt_length / validate_pdf_limits already nest detail as an object -- confirms the fix makes all three /chat 413s consistent, not just the new one")
    from fastapi import HTTPException
    try:
        server.validate_doubt_length("x" * (server.MAX_DOUBT_LENGTH + 1))
        check("validate_doubt_length raised", False)
    except HTTPException as e:
        check("validate_doubt_length's 413 detail is an object with a message", isinstance(e.detail, dict) and "message" in e.detail, e.detail)

    async def _unreadable():
        try:
            await server.validate_pdf_limits("not-valid-base64-pdf-data!!!", "")
            return None
        except HTTPException as e:
            return e.detail

    detail = asyncio.run(_unreadable())
    check("validate_pdf_limits' unreadable-PDF 413 detail is an object with a message", isinstance(detail, dict) and "message" in detail, detail)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_chat_oversize_returns_clear_413()
    test_chat_just_under_cap_passes_through()
    test_other_413_shapes_already_match_this_object_shape()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        sys.exit(1)
