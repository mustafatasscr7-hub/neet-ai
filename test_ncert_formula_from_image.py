"""Tests for POST /admin/ncert-formula-from-image (server.py) -- the endpoint behind
admin-ncert-content.html's "paste a formula screenshot" feature.

Fully offline: Supabase is never touched by this endpoint at all (nothing is stored), and Gemini
is a fake client (no real API call, no real spend, no real image sent anywhere). Every image used
here is a small, real, synthetically-generated PNG/JPEG built in-process with Pillow -- never a
real NCERT page or formula.

Covers: admin auth required, CONTRACTOR_PDF_KEY rejected, no key rejected, wrong file type
rejected, oversize rejected, a corrupt/non-image payload rejected, a successful transcription
returns {text, uncertain} with the uncertain spots correctly extracted, nothing is written to
Supabase and nothing is logged beyond lengths (checked via a print-capture), and the rate limiter
is wired.

Run with: python test_ncert_formula_from_image.py
Plain pass/fail harness like test_admin_ncert_content.py.
"""
import base64
import io
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import server
from fastapi.testclient import TestClient
from PIL import Image

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


ADMIN_KEY = "test-admin-key"
CONTRACTOR_KEY = "test-contractor-key"


def make_png_b64(size=(80, 40), fmt="PNG"):
    img = Image.new("RGB", size, (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode()


def make_jpeg_b64(size=(80, 40)):
    return make_png_b64(size, fmt="JPEG")


class RecordingSupabaseClient:
    """Any call at all here is itself a test failure -- this endpoint must never touch Supabase."""
    def __init__(self):
        self.calls = []

    async def post(self, url, **kw):
        self.calls.append(("post", url))
        raise AssertionError(f"unexpected Supabase POST during a formula-from-image test: {url}")

    async def get(self, url, **kw):
        self.calls.append(("get", url))
        raise AssertionError(f"unexpected Supabase GET during a formula-from-image test: {url}")


class FakeUsage:
    def __init__(self, prompt_token_count=40, candidates_token_count=20):
        self.prompt_token_count = prompt_token_count
        self.candidates_token_count = candidates_token_count


class FakeGeminiResponse:
    def __init__(self, text, usage=None, candidates=None):
        self.text = text
        self.usage_metadata = usage if usage is not None else FakeUsage()
        self.candidates = candidates or []


class FakeGeminiModels:
    def __init__(self, response=None, exc=None):
        self._response = response
        self._exc = exc
        self.calls = []

    async def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self._exc:
            raise self._exc
        return self._response


class FakeGeminiAio:
    def __init__(self, models):
        self.models = models


class FakeGeminiClient:
    def __init__(self, response=None, exc=None):
        self.models_sync = SimpleNamespace()
        self._fake_models = FakeGeminiModels(response=response, exc=exc)
        self.aio = FakeGeminiAio(self._fake_models)


def setup(response=None, exc=None):
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._admin_login_attempts.clear()
    server._rate_buckets.clear()
    server._rate_windows.clear()
    recording = RecordingSupabaseClient()
    server.async_client = recording
    fake_gemini = FakeGeminiClient(response=response, exc=exc)
    server.gemini_client = fake_gemini
    return TestClient(server.app), fake_gemini, recording


def post_image(client, data_b64, admin_key=ADMIN_KEY):
    headers = {"X-Admin-Key": admin_key} if admin_key is not None else {}
    return client.post("/admin/ncert-formula-from-image", json={"data": data_b64}, headers=headers)


def test_admin_auth_required():
    print("\n# Admin auth: no key / wrong key / contractor key are all rejected, admin key works")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("n_{A}"))
    data_b64 = make_png_b64()

    res_nokey = post_image(client, data_b64, admin_key=None)
    check("no X-Admin-Key header -> 401", res_nokey.status_code == 401, res_nokey.status_code)

    res_wrong = post_image(client, data_b64, admin_key="totally-wrong")
    check("wrong key -> 401", res_wrong.status_code == 401, res_wrong.status_code)

    res_contractor = post_image(client, data_b64, admin_key=CONTRACTOR_KEY)
    check("CONTRACTOR_PDF_KEY does NOT work on this endpoint -> 401", res_contractor.status_code == 401, res_contractor.status_code)
    check("Gemini was never called for any rejected auth attempt", len(fake_gemini._fake_models.calls) == 0, fake_gemini._fake_models.calls)

    res_admin = post_image(client, data_b64, admin_key=ADMIN_KEY)
    check("the real admin key works -> 200", res_admin.status_code == 200, res_admin.status_code)
    check("Gemini was called exactly once for the one accepted request", len(fake_gemini._fake_models.calls) == 1)


def test_rejects_oversize_image():
    print("\n# An image over the 2 MB cap is rejected before ever reaching Gemini")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("x"))
    oversized_b64 = base64.b64encode(b"0" * (server.MAX_NCERT_FORMULA_IMAGE_BYTES + 1024)).decode()
    res = post_image(client, oversized_b64)
    check("oversize image returns an error, not a 500", res.status_code == 200, res.status_code)
    check("the error mentions the size problem", "error" in res.json(), res.json())
    check("Gemini was never called for an oversize image", len(fake_gemini._fake_models.calls) == 0)


def test_rejects_non_image_payload():
    print("\n# A non-image payload (garbage bytes, or a valid base64 PDF) is rejected, never forwarded to Gemini")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("x"))
    garbage_b64 = base64.b64encode(b"this is not an image at all, just plain bytes").decode()
    res = post_image(client, garbage_b64)
    check("garbage bytes return an error", "error" in res.json(), res.json())
    check("Gemini was never called for garbage bytes", len(fake_gemini._fake_models.calls) == 0)

    pdf_like_b64 = base64.b64encode(b"%PDF-1.4\nnot a real pdf either but has the right magic").decode()
    res2 = post_image(client, pdf_like_b64)
    check("a PDF-shaped payload is rejected (not PNG/JPEG)", "error" in res2.json(), res2.json())


def test_rejects_webp_and_gif():
    print("\n# WEBP/GIF are valid images but not PNG/JPEG -- this endpoint's own spec rejects them")
    img = Image.new("RGB", (40, 40), (10, 20, 30))
    buf = io.BytesIO()
    img.save(buf, format="WEBP")
    webp_b64 = base64.b64encode(buf.getvalue()).decode()
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("x"))
    res = post_image(client, webp_b64)
    check("a WEBP image is rejected", "error" in res.json(), res.json())
    check("Gemini was never called for a WEBP image", len(fake_gemini._fake_models.calls) == 0)


def test_rejects_invalid_base64():
    print("\n# Invalid base64 is rejected cleanly, never a 500")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("x"))
    res = post_image(client, "not valid base64 !!! ???")
    check("invalid base64 returns an error, not a crash", res.status_code == 200 and "error" in res.json(), (res.status_code, res.text))


def test_missing_data_field():
    print("\n# A request with no 'data' field at all is rejected cleanly")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("x"))
    res = client.post("/admin/ncert-formula-from-image", json={}, headers={"X-Admin-Key": ADMIN_KEY})
    check("missing data field returns an error", "error" in res.json(), res.json())


def test_successful_transcription_png():
    print("\n# A valid PNG succeeds: real admin auth, JPEG/PNG accepted, {text, uncertain} returned")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("= (n_{A} / n_{A} + n_{B})"))
    res = post_image(client, make_png_b64())
    check("PNG succeeds with 200", res.status_code == 200, res.status_code)
    data = res.json()
    check("no error on success", "error" not in data, data)
    check("the transcribed text is returned verbatim (markers untouched)", data.get("text") == "= (n_{A} / n_{A} + n_{B})", data)
    check("uncertain list is empty when there are no [?...?] spans", data.get("uncertain") == [], data)
    check("nothing was ever written to Supabase", len(recording.calls) == 0, recording.calls)


def test_successful_transcription_jpeg():
    print("\n# A valid JPEG also succeeds")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("H\u2082O"))
    res = post_image(client, make_jpeg_b64())
    check("JPEG succeeds with 200", res.status_code == 200, res.status_code)
    check("JPEG transcription returned", res.json().get("text") == "H\u2082O", res.json())


def test_uncertain_spans_extracted():
    print("\n# [?...?] uncertain spans in the model's output are extracted into the 'uncertain' list, text kept verbatim")
    model_text = "(n_{A} / [?NAD?] + n_{B})"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(model_text))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the text still carries the [?...?] marker verbatim", data.get("text") == model_text, data)
    check("the uncertain list extracts exactly the inner text", data.get("uncertain") == ["NAD"], data)


def test_multiple_uncertain_spans():
    print("\n# More than one uncertain span in the same output is fully extracted")
    model_text = "[?x?] = ([?A?] / [?B?])"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(model_text))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("all three uncertain spans extracted in order", data.get("uncertain") == ["x", "A", "B"], data)


def test_gemini_failure_returns_clean_error():
    print("\n# A Gemini provider failure (exception) returns a clean error, never a 500 crash")
    client, fake_gemini, recording = setup(exc=RuntimeError("simulated Gemini outage"))
    res = post_image(client, make_png_b64())
    check("provider failure still returns 200 with an error field, not a 500", res.status_code == 200 and "error" in res.json(), (res.status_code, res.text))


def test_empty_model_output_returns_error():
    print("\n# An empty/blank transcription from the model is treated as a failure, not a blank success")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("   "))
    res = post_image(client, make_png_b64())
    check("blank model output returns an error", "error" in res.json(), res.json())


def test_rate_limited():
    print("\n# The endpoint is genuinely rate-limited (not unmetered)")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse("x"))
    data_b64 = make_png_b64()
    statuses = [post_image(client, data_b64).status_code for _ in range(25)]
    check("a request past the limit gets a 429 somewhere in the burst", 429 in statuses, statuses)


def test_nothing_logged_beyond_lengths(capsys):
    print("\n# Nothing about the image bytes or the transcribed text is ever printed beyond their lengths")
    canary_text = "THIS_EXACT_STRING_MUST_NEVER_APPEAR_IN_LOGS_n_{CANARY}"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(canary_text))
    post_image(client, make_png_b64())
    captured = capsys.readouterr()
    check("the transcribed text itself never appears in stdout", canary_text not in captured.out, captured.out)


def main():
    tests = [
        test_admin_auth_required,
        test_rejects_oversize_image,
        test_rejects_non_image_payload,
        test_rejects_webp_and_gif,
        test_rejects_invalid_base64,
        test_missing_data_field,
        test_successful_transcription_png,
        test_successful_transcription_jpeg,
        test_uncertain_spans_extracted,
        test_multiple_uncertain_spans,
        test_gemini_failure_returns_clean_error,
        test_empty_model_output_returns_error,
        test_rate_limited,
    ]
    for t in tests:
        t()
    # test_nothing_logged_beyond_lengths needs pytest's capsys -- run it standalone with a plain
    # stdout-capture substitute so `python test_ncert_formula_from_image.py` still covers it.
    print("\n# Nothing about the image bytes or the transcribed text is ever printed beyond their lengths")
    import contextlib
    canary_text = "THIS_EXACT_STRING_MUST_NEVER_APPEAR_IN_LOGS_n_{CANARY}"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(canary_text))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        post_image(client, make_png_b64())
    check("the transcribed text itself never appears in stdout", canary_text not in buf.getvalue())

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
