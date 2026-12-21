"""Regression test for images staying attached for the whole chat (not just the turn they were
attached on) -- see _resolve_chat_images, ChatImageHistoryEntry and the combined images/pdf
dispatch branch in server.py. Mirrors test_pdf_history.py's structure for the equivalent PDF
feature. Covers the actual reported-class bug (a follow-up turn like "why"/"explain step 3" with
no fresh `images` field used to reach the model with zero access to the photo) plus the count-cap
trim and the missing-Storage-object fallback, all without touching real Storage or Gemini.

Run with: python test_image_history.py
"""
import asyncio
import base64
import inspect
import os
import sys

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


@pytest.fixture
def mocked_fetch(monkeypatch):
    """Stands in for the one network dependency _resolve_chat_images can reach -- Supabase
    Storage (_fetch_chat_upload_image_bytes) -- so the resolution logic itself is exercised with
    zero real I/O."""
    before = len(_failed)
    calls = {"fetch": 0}

    async def fake_fetch(ref, user_id):
        calls["fetch"] += 1
        if ref.endswith("missing.jpg"):
            return None
        return (f"bytes-for-{ref}".encode(), "image/jpeg")

    monkeypatch.setattr(server, "_fetch_chat_upload_image_bytes", fake_fetch)
    yield calls
    assert_no_new_check_failures(_failed, before)


def _entry(ref, media_type="image/jpeg"):
    return server.ChatImageHistoryEntry(ref=ref, media_type=media_type)


def _fresh(data_bytes=b"fresh-image"):
    return server.ImageAttachment(data=base64.b64encode(data_bytes).decode(), media_type="image/jpeg")


def test_resolve_chat_images_pure_followup_no_fresh_attachment(mocked_fetch):
    print("\n# the actual reported-class bug: a follow-up turn with NO new `images` still gets the real photo")
    history = [_entry("chat-upload://u1/a.jpg")]
    # Exactly what a follow-up ("why", "explain step 3") sends: no fresh images, the chat's own
    # earlier image only in image_history.
    result = asyncio.run(server._resolve_chat_images([], history, "u1"))
    check("Storage was fetched for the earlier image", mocked_fetch["fetch"] == 1)
    check("the model still gets a real Part for the photo", len(result.parts) == 1)
    check("nothing dropped", result.dropped_count == 0)


def test_resolve_chat_images_missing_object_is_dropped_not_fatal(mocked_fetch):
    print("\n# an image whose Storage object is gone is silently dropped, never a crash/visible error")
    history = [_entry("chat-upload://u1/missing.jpg")]
    result = asyncio.run(server._resolve_chat_images([], history, "u1"))
    check("no Part built for it", result.parts == [])
    check("counted in dropped_count", result.dropped_count == 1)


def test_resolve_chat_images_fresh_always_kept_history_fills_remaining_room(mocked_fetch):
    print("\n# fresh images are always kept; history fills whatever room is left, most-recent-first")
    history = [_entry(f"chat-upload://u1/old{i}.jpg") for i in range(5)]  # oldest..newest
    fresh = [_fresh(b"fresh-1"), _fresh(b"fresh-2")]
    result = asyncio.run(server._resolve_chat_images(fresh, history, "u1"))
    check("capped at _CHAT_IMAGE_HISTORY_MAX_TOTAL total (6)", len(result.parts) == server._CHAT_IMAGE_HISTORY_MAX_TOTAL, len(result.parts))
    # room for history = 6 - 2 fresh = 4, so the single oldest ("old0") is the one trimmed
    check("the single oldest history image was trimmed to make room", result.dropped_count == 1)
    check("fresh images are always kept regardless of trim", len(fresh) == 2)


def test_resolve_chat_images_no_media_is_a_noop(mocked_fetch):
    print("\n# no fresh images and no image_history -- nothing to resolve, no Storage calls")
    result = asyncio.run(server._resolve_chat_images([], [], "u1"))
    check("no parts", result.parts == [])
    check("no Storage fetch attempted", mocked_fetch["fetch"] == 0)
    check("nothing dropped", result.dropped_count == 0)


def test_correction_redirect_forwards_every_parameter():
    print("\n# a text correction after TWO earlier images must not lose the earlier image, "
          "running_summary, or pdf_history on the image-redirect -- see _build_correction_redirect_kwargs")
    sig = inspect.signature(server.stream_response)
    # Exactly the arguments a real recursive call would have captured via `dict(locals())` at
    # stream_response's own first line -- built from the function's own signature (not a
    # hand-typed subset) so this test automatically covers any parameter added later too.
    original_kwargs = {name: param.default if param.default is not inspect.Parameter.empty else None
                        for name, param in sig.parameters.items()}
    two_images_history = [_entry("chat-upload://u1/old1.jpg"), _entry("chat-upload://u1/old2.jpg")]
    original_kwargs.update({
        "text": "no this is a dicot", "images": [], "pdf": None,
        "running_summary": "earlier discussed photosynthesis",
        "pdf_history": [server.ChatPdfHistoryEntry(ref="chat-upload://u1/notes.pdf", name="notes.pdf")],
        "image_history": two_images_history,
    })
    refetched = [_fresh(b"refetched-latest")]
    redirected = server._build_correction_redirect_kwargs(original_kwargs, refetched)
    check("images swapped for the refetched one", redirected["images"] == refetched)
    check("pdf cleared", redirected["pdf"] is None)
    check("both earlier images still forwarded via image_history", redirected["image_history"] == two_images_history, redirected["image_history"])
    check("running_summary still forwarded", redirected["running_summary"] == "earlier discussed photosynthesis")
    check("pdf_history still forwarded", redirected["pdf_history"] == original_kwargs["pdf_history"])
    check("every other original argument forwarded unchanged",
          all(redirected[k] == v for k, v in original_kwargs.items() if k not in ("images", "pdf")))


def test_answer_cache_skip_reason_covers_image_history():
    print("\n# the shared text-answer cache must never serve a cached reply over a real image/PDF")
    check("image_history alone forces a cache skip",
          server._answer_cache_skip_reason([], None, [], "", False, pdf_history=None, image_history=[_entry("chat-upload://u1/a.jpg")]) == "media")
    check("no media at all does not force a skip",
          server._answer_cache_skip_reason([], None, [], "", False) is None)


def test_leading_chat_status_code():
    print("\n# the /chat route's X-Chat-Status header -- see _leading_chat_status_code -- must "
          "match stream_response's own media-branch gate exactly, plus the image-correction case "
          "that gate alone doesn't cover")
    pdf_hist = [server.ChatPdfHistoryEntry(ref="chat-upload://u1/notes.pdf", name="notes.pdf")]
    img_hist = [_entry("chat-upload://u1/a.jpg")]
    check("no media at all -> None",
          server._leading_chat_status_code("what is osmosis", [], [], None, [], []) is None)
    check("fresh pdf only -> reading_pdf",
          server._leading_chat_status_code("explain this", [], [], "base64pdfbytes", [], []) == "reading_pdf")
    check("pdf_history only (pure follow-up, no fresh pdf) -> reading_pdf",
          server._leading_chat_status_code("why", [], [], None, pdf_hist, []) == "reading_pdf")
    check("fresh image only -> looking_image",
          server._leading_chat_status_code("solve this", [], [_fresh()], None, [], []) == "looking_image")
    check("image_history only (pure follow-up, no fresh image) -> looking_image",
          server._leading_chat_status_code("explain step 3", [], [], None, [], img_hist) == "looking_image")
    check("pdf and image together -> reading_files",
          server._leading_chat_status_code("help with both", [], [_fresh()], "base64pdfbytes", [], []) == "reading_files")
    correction_history = [
        {"role": "user", "images": ["chat-upload://u1/old.jpg"]},
        {"role": "ai", "text": "That's a monocot leaf."},
    ]
    check("text correction of an earlier image answer -> looking_image even with no fresh/history image",
          server._leading_chat_status_code("no this is a dicot", correction_history, [], None, [], []) == "looking_image")
    check("same correction history but a genuinely new question -> no false positive",
          server._leading_chat_status_code("what is the krebs cycle", correction_history, [], None, [], []) is None)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_answer_cache_skip_reason_covers_image_history()
    test_leading_chat_status_code()
    test_correction_redirect_forwards_every_parameter()
    for fn in (test_resolve_chat_images_pure_followup_no_fresh_attachment, test_resolve_chat_images_missing_object_is_dropped_not_fatal,
               test_resolve_chat_images_fresh_always_kept_history_fills_remaining_room, test_resolve_chat_images_no_media_is_a_noop):
        calls = {"fetch": 0}

        async def fake_fetch(ref, user_id, _c=calls):
            _c["fetch"] += 1
            if ref.endswith("missing.jpg"):
                return None
            return (f"bytes-for-{ref}".encode(), "image/jpeg")

        server._fetch_chat_upload_image_bytes = fake_fetch
        fn(calls)
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
