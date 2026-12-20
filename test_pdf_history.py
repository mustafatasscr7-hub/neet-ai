"""Regression test for PDFs staying attached for the whole chat (not just the turn they were
attached on) -- see _resolve_chat_pdfs, _select_pdfs_within_page_cap and ChatPdfHistoryEntry in
server.py. Covers the actual reported bug (a follow-up turn with no fresh `pdf` field used to
reach the model with zero access to the real document) plus the page-cap trim and the Files API
reuse/re-upload/fallback paths, all without touching real Storage or Gemini.

Also covers a second, later bug in the same feature: _format_recent_history_for_media's own
"base your answer on the media, never just on what was already being discussed" caveat -- right
for a genuinely new attachment, wrong for a follow-up turn with no new attachment of its own,
where it told the model to ignore the conversation and re-solve a different question out of the
already-seen PDF instead of explaining the answer it just gave. See its fresh_attachment param.

Run with: python test_pdf_history.py
"""
import asyncio
import base64
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
import server
from conftest import assert_no_new_check_failures

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


class _FakeGeminiFile:
    def __init__(self, uri):
        self.uri = uri
        self.name = "files/fake"
        self.state = server.genai_types.FileState.ACTIVE
        self.expiration_time = datetime.now(timezone.utc) + timedelta(hours=48)


@pytest.fixture
def mocked_io(monkeypatch):
    """Stands in for both network dependencies _resolve_chat_pdfs can reach -- Supabase Storage
    (_fetch_chat_upload_pdf_bytes) and Gemini's Files API (_upload_pdf_to_gemini_files) -- so the
    resolution logic itself is exercised with zero real I/O. Records call counts so a reused,
    not-near-expiry Files API URI can be asserted to skip both entirely."""
    before = len(_failed)
    calls = {"fetch": 0, "upload": 0}

    async def fake_fetch(ref, user_id):
        calls["fetch"] += 1
        return None if ref.endswith("missing.pdf") else b"%PDF-fake"

    async def fake_upload(pdf_bytes, name):
        calls["upload"] += 1
        if name == "fails-upload.pdf":
            raise RuntimeError("Files API down")
        return _FakeGeminiFile(uri=f"gs://uploaded/{name}")

    async def fake_page_count(pdf_b64):
        return (base64.b64decode(pdf_b64), 5)

    monkeypatch.setattr(server, "_fetch_chat_upload_pdf_bytes", fake_fetch)
    monkeypatch.setattr(server, "_upload_pdf_to_gemini_files", fake_upload)
    monkeypatch.setattr(server, "_decode_pdf_and_count_pages", lambda b64: (base64.b64decode(b64), 5))
    yield calls
    assert_no_new_check_failures(_failed, before)


def _entry(ref, name, pages, uri=None, expiry=None):
    return server.ChatPdfHistoryEntry(ref=ref, name=name, pages=pages, gemini_uri=uri, gemini_expiry=expiry)


def test_select_pdfs_within_page_cap():
    print("\n# _select_pdfs_within_page_cap: pure page-budget trim, most-recent-last")
    cands = [{"pages": 10}, {"pages": 8}, {"pages": 5}]  # oldest..newest
    kept, dropped = server._select_pdfs_within_page_cap(cands, max_pages=20)
    check("keeps the most recent ones that fit (newest-first budget)", kept == [cands[1], cands[2]] and dropped == [cands[0]], (kept, dropped))

    huge = [{"pages": 999}]
    kept, dropped = server._select_pdfs_within_page_cap(huge, max_pages=5)
    check("the single most recent candidate is never dropped, even over cap alone", kept == huge and dropped == [])

    unknown = [{"pages": None}, {"pages": None}]
    kept, dropped = server._select_pdfs_within_page_cap(unknown, max_pages=1)
    check("an unknown page count is never the reason a PDF gets dropped", kept == unknown and dropped == [])


def test_resolve_chat_pdfs_reuses_fresh_uri(mocked_io):
    print("\n# a non-expiring Files API URI is reused with zero Storage/Gemini calls")
    fresh = (datetime.now(timezone.utc) + timedelta(hours=10)).isoformat()
    history = [_entry("chat-upload://u1/pdfs/a.pdf", "old.pdf", 5, uri="gs://old", expiry=fresh)]
    result = asyncio.run(server._resolve_chat_pdfs(None, "", None, history, "u1", "free"))
    check("reused, no Storage fetch", mocked_io["fetch"] == 0, mocked_io)
    check("reused, no fresh Gemini upload", mocked_io["upload"] == 0, mocked_io)
    check("exactly one Part built, nothing dropped", len(result.parts) == 1 and not result.dropped_names)
    check("no PDFINFO trailer needed -- nothing changed for the client to persist", not result.file_info_updates)


def test_resolve_chat_pdfs_follow_up_without_fresh_attachment(mocked_io):
    print("\n# the actual reported bug: a follow-up turn with NO new `pdf` still gets the real PDF")
    expired = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    history = [_entry("chat-upload://u1/pdfs/b.pdf", "notes.pdf", 5, uri="gs://stale", expiry=expired)]
    # Exactly what a follow-up ("give Q1") sends: no `pdf`, the chat's own PDF only in pdf_history.
    result = asyncio.run(server._resolve_chat_pdfs(None, "", None, history, "u1", "free"))
    check("Storage was fetched to re-upload the expired file", mocked_io["fetch"] == 1)
    check("re-uploaded to Gemini's Files API", mocked_io["upload"] == 1)
    check("the model still gets a real Part for the document", len(result.parts) == 1)
    check("refreshed uri/expiry reported back for the client to persist",
          result.file_info_updates.get("chat-upload://u1/pdfs/b.pdf", {}).get("uri") == "gs://uploaded/notes.pdf")


def test_resolve_chat_pdfs_missing_object_is_dropped_not_fatal(mocked_io):
    print("\n# a PDF whose Storage object is gone is silently dropped, never a crash/visible error")
    history = [_entry("chat-upload://u1/pdfs/missing.pdf", "gone.pdf", 5)]
    result = asyncio.run(server._resolve_chat_pdfs(None, "", None, history, "u1", "free"))
    check("no Part built for it", result.parts == [])
    check("named in dropped_names for the caller's own-answer notice", result.dropped_names == ["gone.pdf"])


def test_resolve_chat_pdfs_files_api_failure_falls_back_to_inline_bytes(mocked_io):
    print("\n# Files API upload failing never blocks the answer -- falls back to inline bytes")
    history = [_entry("chat-upload://u1/pdfs/c.pdf", "fails-upload.pdf", 5)]
    result = asyncio.run(server._resolve_chat_pdfs(None, "", None, history, "u1", "free"))
    check("a Part is still built (inline-bytes fallback)", len(result.parts) == 1)
    check("nothing persisted -- there's no real uri to reuse next time", not result.file_info_updates)


def test_resolve_chat_pdfs_multiple_labeled_most_recent_last(mocked_io):
    print("\n# several PDFs in one chat: both included, most-recent-last, labeled by filename")
    fresh = (datetime.now(timezone.utc) + timedelta(hours=10)).isoformat()
    history = [_entry("chat-upload://u1/pdfs/d.pdf", "first.pdf", 3, uri="gs://d", expiry=fresh)]
    current_b64 = base64.b64encode(b"%PDF-current").decode()
    result = asyncio.run(server._resolve_chat_pdfs(current_b64, "second.pdf", "chat-upload://u1/pdfs/e.pdf", history, "u1", "pro"))
    check("4 parts: [label, pdf] x 2", len(result.parts) == 4, result.parts)
    check("older PDF labeled first", result.parts[0].text == "[Attached PDF: first.pdf]")
    check("this turn's own PDF labeled last (most recent last)", result.parts[2].text == "[Attached PDF: second.pdf]")
    check("a single PDF alone never gets a label (first-turn shape unchanged)",
          len(asyncio.run(server._resolve_chat_pdfs(current_b64, "solo.pdf", "chat-upload://u1/pdfs/f.pdf", [], "u1", "pro")).parts) == 1)


def test_format_recent_history_for_media_followup_vs_fresh():
    print("\n# _format_recent_history_for_media: follow-up (no fresh attachment) vs a genuinely new one")
    history = [
        {"role": "user", "text": "Q4"},
        {"role": "assistant", "text": "Correct option: b) Mitochondria\n\nMitochondria are the site of aerobic respiration..."},
    ]
    fresh = server._format_recent_history_for_media(history, fresh_attachment=True)
    followup = server._format_recent_history_for_media(history, fresh_attachment=False)
    check("fresh attachment keeps the original 'read the media itself' caveat",
          "never just on what was already being discussed" in fresh)
    check("follow-up framing drops that caveat (it's backwards for a continuation turn)",
          "never just on what was already being discussed" not in followup)
    check("follow-up framing tells the model to explain, not re-solve, for a short/ambiguous message",
          "WITHOUT a" in followup and "Correct option" in followup)
    check("follow-up framing still only skips a new question when the student doesn't name one",
          "Only pick a new question from the document when the student's own message clearly "
          "names or asks for one" in followup)
    check("both still carry the actual turn-1 exchange", all(s in fresh and s in followup for s in ("Q4", "Mitochondria")))
    check("default stays fresh_attachment=True (images branch call site is unchanged)",
          server._format_recent_history_for_media(history) == fresh)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_format_recent_history_for_media_followup_vs_fresh()
    test_select_pdfs_within_page_cap()
    for fn in (test_resolve_chat_pdfs_reuses_fresh_uri, test_resolve_chat_pdfs_follow_up_without_fresh_attachment,
               test_resolve_chat_pdfs_missing_object_is_dropped_not_fatal, test_resolve_chat_pdfs_files_api_failure_falls_back_to_inline_bytes,
               test_resolve_chat_pdfs_multiple_labeled_most_recent_last):
        calls = {"fetch": 0, "upload": 0}

        async def fake_fetch(ref, user_id, _c=calls):
            _c["fetch"] += 1
            return None if ref.endswith("missing.pdf") else b"%PDF-fake"

        async def fake_upload(pdf_bytes, name, _c=calls):
            _c["upload"] += 1
            if name == "fails-upload.pdf":
                raise RuntimeError("Files API down")
            return _FakeGeminiFile(uri=f"gs://uploaded/{name}")

        server._fetch_chat_upload_pdf_bytes = fake_fetch
        server._upload_pdf_to_gemini_files = fake_upload
        server._decode_pdf_and_count_pages = lambda b64: (base64.b64decode(b64), 5)
        fn(calls)
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
