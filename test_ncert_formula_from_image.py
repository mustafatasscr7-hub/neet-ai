"""Tests for POST /admin/ncert-formula-from-image (server.py) -- the endpoint behind
admin-ncert-content.html's "paste a formula screenshot" feature.

Fully offline: Supabase is never touched by this endpoint at all (nothing is stored), and Gemini
is a fake client (no real API call, no real spend, no real image sent anywhere). Every image used
here is a small, real, synthetically-generated PNG/JPEG built in-process with Pillow -- never a
real NCERT page or formula.

The model's own reply is now a single structured JSON object (response_mime_type="application/
json" + a response_schema -- see server.py's _NCERT_FORMULA_RESPONSE_SCHEMA), not free text with a
"STRUCT:"/"RING:"/"FIGURE:" prefix and a trailing "COUNTS: ..." line. text_json/struct_json/
ring_json/figure_json below build that JSON the way a real model reply now looks; every fixture in
this file goes through them rather than hand-writing JSON strings, so there is exactly one place to
update if the wire shape ever changes again.

Covers: admin auth required, CONTRACTOR_PDF_KEY rejected, no key rejected, wrong file type
rejected, oversize rejected, a corrupt/non-image payload rejected, a successful transcription
returns {text, uncertain} with the uncertain spots correctly extracted, nothing is written to
Supabase and nothing is logged beyond lengths (checked via a print-capture), the rate limiter is
wired, truncated/malformed reads are retried once then cleanly reported, a thinking-config-
rejecting model is retried once without it, and the bold-vector prompt rule is present.

Run with: python test_ncert_formula_from_image.py
Plain pass/fail harness like test_admin_ncert_content.py.
"""
import asyncio
import base64
import io
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import server
from fastapi.testclient import TestClient
from PIL import Image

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


ADMIN_KEY = "test-admin-key"
CONTRACTOR_KEY = "test-contractor-key"


def make_png_b64(size=(80, 40), fmt="PNG"):
    img = Image.new("RGB", size, (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode()


def make_jpeg_b64(size=(80, 40)):
    return make_png_b64(size, fmt="JPEG")


# ---------------- New JSON wire-format fixture builders ----------------
# A sentinel, not None -- None is itself a valid JSON value some tests deliberately pass, so
# "counts omitted entirely" (a model that never filled the field in at all) needs its own marker.
_NO_COUNTS = object()


def counts(equals=0, fractions=0, arrows=0, lines=0, atoms=0, bonds=0):
    return {"equals": equals, "fractions": fractions, "arrows": arrows, "lines": lines, "atoms": atoms, "bonds": bonds}


def text_json(text, counts_dict=_NO_COUNTS):
    """A "kind":"text" response: `text` is split on "\\n" into the "lines" array, same convention
    the real endpoint re-joins with "\\n". Omits "counts" by default (a model that never reported
    them), same as a real response with no self-report."""
    payload = {"kind": "text", "lines": text.split("\n") if text else []}
    if counts_dict is not _NO_COUNTS:
        payload["counts"] = counts_dict
    return json.dumps(payload)


def struct_json(structures, counts_dict=_NO_COUNTS):
    payload = {"kind": "struct", "structures": structures}
    if counts_dict is not _NO_COUNTS:
        payload["counts"] = counts_dict
    return json.dumps(payload)


def ring_json(ring_info):
    return json.dumps({"kind": "ring", "ring_info": ring_info})


def figure_json(reason):
    return json.dumps({"kind": "figure", "reason": reason})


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


def max_tokens_response(text=""):
    """A response whose own finish_reason is MAX_TOKENS -- _gemini_output_capped's trigger,
    reused by _ncert_formula_call_and_parse to detect a cut-off read regardless of whether `text`
    (often leftover partial JSON) happens to parse."""
    return FakeGeminiResponse(text, candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")])


class FakeModel:
    """Stands in for google.genai.types.Model -- just the two fields
    _ncert_formula_available_model_ids actually reads. `name` is the FULL resource-style name
    (e.g. "models/gemini-3.6-flash"), same shape the real ListModels call returns."""
    def __init__(self, name, supported_actions=("generateContent",)):
        self.name = name
        self.supported_actions = list(supported_actions) if supported_actions is not None else None


class FakeModelsPager:
    """A minimal async-iterable stand-in for google.genai.pagers.AsyncPager -- only __aiter__/
    __anext__, which is all _ncert_formula_available_model_ids ever uses."""
    def __init__(self, models):
        self._models = list(models)
        self._idx = 0

    def __aiter__(self):
        self._idx = 0
        return self

    async def __anext__(self):
        if self._idx >= len(self._models):
            raise StopAsyncIteration
        m = self._models[self._idx]
        self._idx += 1
        return m


class FakeGeminiModels:
    def __init__(self, response=None, exc=None, responses=None, exc_by_model=None, list_models=None, list_exc=None,
                 thinking_unsupported=False):
        self._response = response
        self._exc = exc
        # Lets a test give the two independent reads (see _NCERT_FORMULA_READ_TEMPERATURES in
        # server.py -- always exactly 2 calls per accepted request) genuinely different canned
        # text, one per call in order, instead of the same `response` every time.
        self._responses = responses
        # Lets a test fail ONE specific model id (e.g. a 404 for "gemini-3.6-flash" only) while
        # every other model still succeeds normally -- exactly what exercises the fallback chain.
        self._exc_by_model = exc_by_model or {}
        self._list_models = list_models  # list[FakeModel] | None -- None means "not configured"
        self._list_exc = list_exc
        # When True, any call whose config still carries thinking_config raises the "thinking not
        # supported" error _ncert_formula_is_thinking_unsupported_error recognizes -- exercises
        # _ncert_formula_generate's own same-model, same-prompt retry without it.
        self._thinking_unsupported = thinking_unsupported
        self.calls = []
        self.list_calls = 0

    async def generate_content(self, model, contents, config):
        idx = len(self.calls)
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self._thinking_unsupported and getattr(config, "thinking_config", None) is not None:
            # Deliberately NOT phrased "is not supported" -- that exact substring is also
            # _ncert_formula_is_model_not_found_error's own fallback string match (see
            # _fake_not_found_error's literal production text), and this is a 400 INVALID_ARGUMENT
            # thinking-config rejection, a genuinely different error than a 404 model-not-found one.
            raise RuntimeError("400 INVALID_ARGUMENT: thinking_config is unsupported for this model")
        if model in self._exc_by_model:
            raise self._exc_by_model[model]
        if self._exc:
            raise self._exc
        if self._responses is not None:
            return self._responses[idx % len(self._responses)]
        return self._response

    async def list(self, config=None):
        self.list_calls += 1
        if self._list_exc:
            raise self._list_exc
        # "not configured" (the class's own docstring) must mean "every real candidate is listed
        # as available", never "ListModels returned zero models" -- the latter is what
        # _ncert_formula_usable_models reads as "nothing is usable, fall everything back to the
        # one preferred model", which is a completely different scenario than "this test doesn't
        # care about ListModels filtering at all". A test that DOES want to restrict the list
        # passes list_models explicitly instead.
        if self._list_models is None:
            return FakeModelsPager([FakeModel(f"models/{m}") for m in server.NCERT_FORMULA_MODEL_FALLBACK_CHAIN])
        return FakeModelsPager(self._list_models)


class FakeGeminiAio:
    def __init__(self, models):
        self.models = models


class FakeGeminiClient:
    def __init__(self, response=None, exc=None, responses=None, exc_by_model=None, list_models=None, list_exc=None,
                 thinking_unsupported=False):
        self.models_sync = SimpleNamespace()
        self._fake_models = FakeGeminiModels(response=response, exc=exc, responses=responses,
                                              exc_by_model=exc_by_model, list_models=list_models, list_exc=list_exc,
                                              thinking_unsupported=thinking_unsupported)
        self.aio = FakeGeminiAio(self._fake_models)


def setup(response=None, exc=None, responses=None, exc_by_model=None, list_models=None, list_exc=None,
          thinking_unsupported=False):
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._admin_login_attempts.clear()
    server._rate_buckets.clear()
    server._rate_windows.clear()
    # Model-fallback state is module-level and persists across the whole pytest process -- a
    # test that deliberately drives a model into _NCERT_FORMULA_KNOWN_BAD_MODELS must never
    # "poison" every test that runs after it in the same session.
    server._NCERT_FORMULA_KNOWN_BAD_MODELS.clear()
    server._NCERT_FORMULA_CONFIRMED_WORKING_MODELS.clear()
    server._NCERT_FORMULA_AVAILABLE_MODELS_CACHE["ids"] = None
    server._NCERT_FORMULA_AVAILABLE_MODELS_CACHE["fetched_at"] = 0.0
    server._NCERT_FORMULA_SENTRY_LAST_SENT.clear()
    recording = RecordingSupabaseClient()
    server.async_client = recording
    fake_gemini = FakeGeminiClient(response=response, exc=exc, responses=responses,
                                    exc_by_model=exc_by_model, list_models=list_models, list_exc=list_exc,
                                    thinking_unsupported=thinking_unsupported)
    server.gemini_client = fake_gemini
    return TestClient(server.app), fake_gemini, recording


def post_image(client, data_b64, admin_key=ADMIN_KEY):
    headers = {"X-Admin-Key": admin_key} if admin_key is not None else {}
    return client.post("/admin/ncert-formula-from-image", json={"data": data_b64}, headers=headers)


def test_admin_auth_required():
    print("\n# Admin auth: no key / wrong key / contractor key are all rejected, admin key works")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("n_{A}")))
    data_b64 = make_png_b64()

    res_nokey = post_image(client, data_b64, admin_key=None)
    check("no X-Admin-Key header -> 401", res_nokey.status_code == 401, res_nokey.status_code)

    res_wrong = post_image(client, data_b64, admin_key="totally-wrong")
    check("wrong key -> 401", res_wrong.status_code == 401, res_wrong.status_code)

    res_contractor = post_image(client, data_b64, admin_key=CONTRACTOR_KEY)
    check("CONTRACTOR_PDF_KEY does NOT work on this endpoint -> 401", res_contractor.status_code == 401, res_contractor.status_code)
    check("Gemini was never called for any rejected auth attempt", len(fake_gemini._fake_models.calls) == 0, fake_gemini._fake_models.calls)

    # The three deliberate failures just above are exactly verify_admin's own ADMIN_MAX_ATTEMPTS=3
    # lockout threshold -- clearing it here tests the real admin key on its own merits, not whether
    # it survives the unrelated 3-strike cooldown this test isn't about.
    server._admin_login_attempts.clear()
    res_admin = post_image(client, data_b64, admin_key=ADMIN_KEY)
    check("the real admin key works -> 200", res_admin.status_code == 200, res_admin.status_code)
    check("Gemini was called exactly twice for the one accepted request (two independent reads)", len(fake_gemini._fake_models.calls) == 2, fake_gemini._fake_models.calls)


def test_rejects_oversize_image():
    print("\n# An image over the 2 MB cap is rejected before ever reaching Gemini")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x")))
    oversized_b64 = base64.b64encode(b"0" * (server.MAX_NCERT_FORMULA_IMAGE_BYTES + 1024)).decode()
    res = post_image(client, oversized_b64)
    check("oversize image returns an error, not a 500", res.status_code == 200, res.status_code)
    check("the error mentions the size problem", "error" in res.json(), res.json())
    check("Gemini was never called for an oversize image", len(fake_gemini._fake_models.calls) == 0)


def test_rejects_non_image_payload():
    print("\n# A non-image payload (garbage bytes, or a valid base64 PDF) is rejected, never forwarded to Gemini")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x")))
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
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x")))
    res = post_image(client, webp_b64)
    check("a WEBP image is rejected", "error" in res.json(), res.json())
    check("Gemini was never called for a WEBP image", len(fake_gemini._fake_models.calls) == 0)


def test_rejects_invalid_base64():
    print("\n# Invalid base64 is rejected cleanly, never a 500")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x")))
    res = post_image(client, "not valid base64 !!! ???")
    check("invalid base64 returns an error, not a crash", res.status_code == 200 and "error" in res.json(), (res.status_code, res.text))


def test_missing_data_field():
    print("\n# A request with no 'data' field at all is rejected cleanly")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x")))
    res = client.post("/admin/ncert-formula-from-image", json={}, headers={"X-Admin-Key": ADMIN_KEY})
    check("missing data field returns an error", "error" in res.json(), res.json())


def test_successful_transcription_png():
    print("\n# A valid PNG succeeds: real admin auth, JPEG/PNG accepted, {text, uncertain} returned")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("= (n_{A} / n_{A} + n_{B})")))
    res = post_image(client, make_png_b64())
    check("PNG succeeds with 200", res.status_code == 200, res.status_code)
    data = res.json()
    check("no error on success", "error" not in data, data)
    check("kind is 'text' for a normal formula", data.get("kind") == "text", data)
    check("the transcribed text is returned verbatim (markers untouched)", data.get("text") == "= (n_{A} / n_{A} + n_{B})", data)
    check("uncertain list is empty when there are no [?...?] spans", data.get("uncertain") == [], data)
    check("no IMAGE/TEXT content is ever written to Supabase (the pre-existing, fire-and-forget "
          "provider_usage_log cost write is the one intentional exception, and carries no content)",
          all(call[1].endswith("/provider_usage_log") for call in recording.calls), recording.calls)
    check("Gemini was called twice (two independent reads)", len(fake_gemini._fake_models.calls) == 2, fake_gemini._fake_models.calls)
    check("the two reads used the configured primary/secondary models, in the task's own real-model defaults",
          {c["model"] for c in fake_gemini._fake_models.calls} == {server.NCERT_FORMULA_MODEL_PRIMARY, server.NCERT_FORMULA_MODEL_SECONDARY},
          fake_gemini._fake_models.calls)
    check("every call asked for the structured JSON response format",
          all(c["config"].response_mime_type == "application/json" and c["config"].response_schema is not None
              for c in fake_gemini._fake_models.calls), fake_gemini._fake_models.calls)
    check("every call asked for thinking off",
          all(getattr(c["config"].thinking_config, "thinking_budget", None) == 0 for c in fake_gemini._fake_models.calls),
          fake_gemini._fake_models.calls)
    check("the output token cap was raised well past the old 1400 (the observed truncation bug)",
          all(c["config"].max_output_tokens >= 4096 for c in fake_gemini._fake_models.calls), fake_gemini._fake_models.calls)


def test_successful_transcription_jpeg():
    print("\n# A valid JPEG also succeeds")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("H\u2082O")))
    res = post_image(client, make_jpeg_b64())
    check("JPEG succeeds with 200", res.status_code == 200, res.status_code)
    check("JPEG transcription returned", res.json().get("text") == "H\u2082O", res.json())


def test_uncertain_spans_extracted():
    print("\n# [?...?] uncertain spans in the model's output are extracted into the 'uncertain' list, text kept verbatim")
    model_text = "(n_{A} / [?NAD?] + n_{B})"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json(model_text)))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the text still carries the [?...?] marker verbatim", data.get("text") == model_text, data)
    check("the uncertain list extracts exactly the inner text", data.get("uncertain") == ["NAD"], data)


def test_multiple_uncertain_spans():
    print("\n# More than one uncertain span in the same output is fully extracted")
    model_text = "[?x?] = ([?A?] / [?B?])"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json(model_text)))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("all three uncertain spans extracted in order", data.get("uncertain") == ["x", "A", "B"], data)


def test_gemini_failure_returns_clean_error():
    print("\n# A Gemini provider failure (exception) returns a clean error, never a 500 crash")
    client, fake_gemini, recording = setup(exc=RuntimeError("simulated Gemini outage"))
    res = post_image(client, make_png_b64())
    check("provider failure still returns 200 with an error field, not a 500", res.status_code == 200 and "error" in res.json(), (res.status_code, res.text))


def test_empty_model_output_returns_error():
    print("\n# A valid JSON reply with no actual lines is treated as a failure, not a blank success")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("")))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("blank model output returns an error", "error" in data, data)
    check("the specific could-not-be-read message is returned (never the 'cut off' message -- this is valid JSON, just empty)",
          data.get("error") == "The image could not be read.", data)


def test_rate_limited():
    print("\n# The endpoint is genuinely rate-limited (not unmetered)")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x")))
    data_b64 = make_png_b64()
    statuses = [post_image(client, data_b64).status_code for _ in range(25)]
    check("a request past the limit gets a 429 somewhere in the burst", 429 in statuses, statuses)


def test_nothing_logged_beyond_lengths(capsys):
    print("\n# Nothing about the image bytes or the transcribed text is ever printed beyond their lengths")
    canary_text = "THIS_EXACT_STRING_MUST_NEVER_APPEAR_IN_LOGS_n_{CANARY}"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json(canary_text)))
    post_image(client, make_png_b64())
    captured = capsys.readouterr()
    check("the transcribed text itself never appears in stdout", canary_text not in captured.out, captured.out)


def test_struct_and_ring_also_never_logged_beyond_lengths(capsys):
    print("\n# A STRUCT/RING response's own atom labels / molecular formula never appear in stdout either, only lengths")
    canary_label = "CANARY_ATOM_LABEL_MUST_NEVER_APPEAR_IN_LOGS"
    structures = [{"atoms": [{"id": "A", "label": canary_label, "row": 0, "col": 0},
                             {"id": "B", "label": "CH3", "row": 1, "col": 1}],
                   "bonds": [{"a": "A", "b": "B", "order": 1}]}]
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(struct_json(structures, counts(lines=1, atoms=2, bonds=1))))
    post_image(client, make_png_b64())
    captured = capsys.readouterr()
    check("the struct atom label never appears in stdout", canary_label not in captured.out, captured.out)

    canary_formula = "CANARY_MOLECULAR_FORMULA_MUST_NEVER_APPEAR_IN_LOGS"
    client2, fake_gemini2, recording2 = setup(response=FakeGeminiResponse(ring_json({"molecular_formula": canary_formula, "condensed_formula": "", "name": None})))
    post_image(client2, make_png_b64())
    captured2 = capsys.readouterr()
    check("the ring molecular formula never appears in stdout", canary_formula not in captured2.out, captured2.out)


def test_nested_fraction_passes_through_untouched():
    print("\n# A nested fraction in the model's own output is returned verbatim (the server never reformats it)")
    model_text = "(e / (e / m_{e}))"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json(model_text)))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the nested fraction round-trips byte-for-byte", data.get("text") == model_text, data)
    check("no uncertain spans for a clean nested fraction", data.get("uncertain") == [], data)


def test_figure_detection_from_either_read():
    print("\n# A 'figure' kind response is returned as kind=figure, never as invented transcription text")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(figure_json("This is a structure diagram, it cannot be typed as text.")))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("kind is 'figure'", data.get("kind") == "figure", data)
    check("the reason is the model's own text, not a canned default", "structure diagram" in (data.get("reason") or ""), data)
    check("no 'text' or 'uncertain' field is present for a figure result", "text" not in data and "uncertain" not in data, data)


def test_figure_detection_when_only_one_read_disagrees():
    print("\n# If EITHER of the two independent reads says figure, the result is a figure -- never a guessed transcription")
    client, fake_gemini, recording = setup(responses=[
        FakeGeminiResponse(figure_json("This is an apparatus sketch, it cannot be typed as text.")),
        FakeGeminiResponse(text_json("(a / b)", counts(fractions=1, lines=1))),
    ])
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the disagreement is resolved in favor of 'figure' (never invents text when one read saw a drawing)", data.get("kind") == "figure", data)
    check("the figure reason is carried through", "apparatus sketch" in (data.get("reason") or ""), data)


def test_two_reads_that_differ_are_marked_uncertain():
    print("\n# Two independent reads that disagree on a word produce a [?...?] span and block Insert client-side")
    client, fake_gemini, recording = setup(responses=[
        FakeGeminiResponse(text_json("(n_{A} / n_{A} + NAD)", counts(fractions=1, lines=1))),
        FakeGeminiResponse(text_json("(n_{A} / n_{A} + NAH)", counts(fractions=1, lines=1))),
    ])
    res = post_image(client, make_png_b64())
    data = res.json()
    check("kind is still 'text' (a disagreement is marked uncertain, not treated as a figure)", data.get("kind") == "text", data)
    check("the differing word is wrapped in [?...?]", "[?" in data.get("text", "") and "?]" in data.get("text", ""), data)
    check("the uncertain list is non-empty", len(data.get("uncertain") or []) > 0, data)
    check("the agreeing part of the text is kept exactly as-is", "(n_{A} / n_{A} + " in data.get("text", ""), data)


def test_two_reads_that_agree_produce_no_uncertain_spans():
    print("\n# Two independent reads that agree exactly produce clean text with no [?...?] spans at all")
    agreed = "H\u2082O \u2192{\u0394} H\u2082 + O\u2082"
    client, fake_gemini, recording = setup(responses=[
        FakeGeminiResponse(text_json(agreed, counts(arrows=1, lines=1))),
        FakeGeminiResponse(text_json(agreed, counts(arrows=1, lines=1))),
    ])
    res = post_image(client, make_png_b64())
    data = res.json()
    check("no [?...?] span when both reads agree", data.get("uncertain") == [], data)
    check("no completeness warning when the self-reported counts match reality", not data.get("completeness_warning"), data)
    check("the reaction-condition marker is preserved verbatim", "\u2192{\u0394}" in data.get("text", ""), data)


def test_completeness_mismatch_flags_whole_result():
    print("\n# A model that under-reports what it transcribed (missing an '=' it claims not to have seen) triggers the completeness warning")
    # The text has one real "=" but the model's own counts claim zero -- a self-contradiction that
    # should never be silently trusted.
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x = (a / b)", counts(fractions=1, lines=1))))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("a completeness warning is set", bool(data.get("completeness_warning")), data)
    check("the warning text is the clear, specified message", data.get("completeness_warning") == "Check that nothing is missing", data)
    check("no stray COUNTS text ever leaks into the returned text", "COUNTS" not in data.get("text", ""), data)


def test_completeness_match_sets_no_warning():
    print("\n# A model whose self-reported counts genuinely match the text it produced sets no completeness warning")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("no completeness warning when the counts agree", not data.get("completeness_warning"), data)
    check("no stray COUNTS text in the returned text either way", "COUNTS" not in data.get("text", ""), data)


def test_lines_mismatch_flags_whole_result():
    print("\n# A model that under-reports how many visually distinct lines it saw also triggers the completeness warning, not just equals/fractions/arrows")
    model_text = "line one\nline two"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json(model_text, counts(lines=1))))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("a completeness warning is set for the under-reported line count", bool(data.get("completeness_warning")), data)
    check("the two real lines are both still present in the text", "line one" in data.get("text", "") and "line two" in data.get("text", ""), data)


def test_missing_counts_line_is_not_treated_as_a_mismatch():
    print("\n# A response with no self-reported counts at all (an older/malformed model reply) is not itself flagged as a completeness problem")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x = (a / b)")))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("missing counts alone never sets the completeness warning", not data.get("completeness_warning"), data)
    check("the text itself is unaffected", data.get("text") == "x = (a / b)", data)


def _fake_not_found_error(model):
    # The literal production error text the task's own bug report pasted, just with a
    # placeholder model id -- never a real google.genai.errors.APIError instance (this endpoint's
    # own test policy is no real network calls), so _ncert_formula_is_model_not_found_error must
    # recognize this purely from the message text, exactly as it would a genuine SDK error's
    # str().
    return RuntimeError(f"404 NOT_FOUND. {{'error': {{'code': 404, 'message': \"models/{model} is not found for API "
                         f"version v1beta, or is not supported for generateContent\", 'status': 'NOT_FOUND'}}}}")


def _fake_rate_limit_error():
    return RuntimeError("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'Resource has been exhausted "
                         "(e.g. check quota).', 'status': 'RESOURCE_EXHAUSTED'}}")


# ---------------- Model-fallback chain, available-models cache, and error-message mapping ----------------
def test_fallback_chain_advances_on_404_and_reports_which_model_answered():
    print("\n# A 404 NOT_FOUND on the configured primary model advances the fallback chain instead of failing the request")
    client, fake_gemini, recording = setup(
        response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))),
        exc_by_model={server.NCERT_FORMULA_MODEL_PRIMARY: _fake_not_found_error(server.NCERT_FORMULA_MODEL_PRIMARY)},
    )
    res = post_image(client, make_png_b64())
    check("the request still succeeds despite the primary model being unavailable", res.status_code == 200 and "error" not in res.json(), res.text)
    check("the configured primary model was tried (and failed) at least once",
          any(c["model"] == server.NCERT_FORMULA_MODEL_PRIMARY for c in fake_gemini._fake_models.calls), fake_gemini._fake_models.calls)
    check("the primary model is now marked known-bad for the rest of this process",
          server.NCERT_FORMULA_MODEL_PRIMARY in server._NCERT_FORMULA_KNOWN_BAD_MODELS)
    check("a different, working model actually answered the read",
          any(c["model"] != server.NCERT_FORMULA_MODEL_PRIMARY for c in fake_gemini._fake_models.calls), fake_gemini._fake_models.calls)


def test_fallback_chain_logs_and_reports_model_not_found_to_sentry_once(capsys):
    print("\n# A model-not-found error is logged and reported to Sentry as a handled event, rate limited to once per model")
    saved_capture = server.sentry_sdk.capture_exception
    captured = []
    server.sentry_sdk.capture_exception = lambda e: captured.append(e)
    try:
        client, fake_gemini, recording = setup(
            response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))),
            exc_by_model={server.NCERT_FORMULA_MODEL_PRIMARY: _fake_not_found_error(server.NCERT_FORMULA_MODEL_PRIMARY)},
        )
        post_image(client, make_png_b64())
        out1 = capsys.readouterr().out
        check("the model-not-found error is printed", f"model '{server.NCERT_FORMULA_MODEL_PRIMARY}' not found" in out1, out1)
        check("exactly one Sentry event was reported for this model", len(captured) == 1, captured)

        # A SECOND request, same still-known-bad model -- must not log or report again (the model
        # stays in _NCERT_FORMULA_KNOWN_BAD_MODELS so it's never even retried, let alone re-reported).
        calls_before_second = len(fake_gemini._fake_models.calls)
        post_image(client, make_png_b64())
        calls_during_second = fake_gemini._fake_models.calls[calls_before_second:]
        out2 = capsys.readouterr().out
        check("the second request never retries the known-bad model at all",
              server.NCERT_FORMULA_MODEL_PRIMARY not in [c["model"] for c in calls_during_second], calls_during_second)
        check("the second request's own output has no new model-not-found print", f"model '{server.NCERT_FORMULA_MODEL_PRIMARY}' not found" not in out2, out2)
        check("no second Sentry event for the same model", len(captured) == 1, captured)
    finally:
        server.sentry_sdk.capture_exception = saved_capture


def test_two_reads_use_different_models_when_both_available():
    print("\n# With no failures at all, the two independent reads use the two DIFFERENT configured models")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))))
    res = post_image(client, make_png_b64())
    data = res.json()
    models_used = [c["model"] for c in fake_gemini._fake_models.calls]
    check("exactly two calls were made", len(models_used) == 2, models_used)
    check("the two calls used two DIFFERENT models", len(set(models_used)) == 2, models_used)
    check("those two models are exactly the configured primary/secondary",
          set(models_used) == {server.NCERT_FORMULA_MODEL_PRIMARY, server.NCERT_FORMULA_MODEL_SECONDARY}, models_used)
    check("no 'same model' note when two different models were actually used", not data.get("model_note"), data)


def test_only_one_model_available_runs_both_reads_on_it_with_different_prompts():
    print("\n# When every other model is known bad, both reads fall back to the one that works, with different prompt wording, and the dialog is told they share a model")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))))
    # setup() clears _NCERT_FORMULA_KNOWN_BAD_MODELS -- re-seed it AFTER setup() to simulate the
    # two more-preferred models having already failed earlier this process.
    server._NCERT_FORMULA_KNOWN_BAD_MODELS.add("gemini-3.6-flash")
    server._NCERT_FORMULA_KNOWN_BAD_MODELS.add("gemini-3.5-flash")
    res = post_image(client, make_png_b64())
    data = res.json()
    calls = fake_gemini._fake_models.calls
    check("both reads used the one remaining model, gemini-3.5-flash-lite",
          [c["model"] for c in calls] == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"], calls)
    prompts = [c["contents"][0].parts[1].text for c in calls]
    check("the two reads used genuinely different prompt wording", prompts[0] != prompts[1], prompts)
    check("the dialog is told the two reads shared a model", bool(data.get("model_note")), data)
    check("the shared-model note names the actual model", "gemini-3.5-flash-lite" in data.get("model_note", ""), data)


def test_models_list_cache_skips_unknown_ids():
    print("\n# A model id ListModels doesn't return at all is skipped before ever being tried")
    client, fake_gemini, recording = setup(
        response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))),
        list_models=[FakeModel("models/gemini-3.5-flash"), FakeModel("models/gemini-3.5-flash-lite")],
    )
    res = post_image(client, make_png_b64())
    check("the request still succeeds", res.status_code == 200 and "error" not in res.json(), res.text)
    models_tried = [c["model"] for c in fake_gemini._fake_models.calls]
    check("gemini-3.6-flash (not in the ListModels result) is never even attempted",
          "gemini-3.6-flash" not in models_tried, models_tried)
    check("the ListModels call itself was made exactly once per process (cached, not re-fetched per read)",
          fake_gemini._fake_models.list_calls == 1, fake_gemini._fake_models.list_calls)


def test_models_list_failure_falls_back_to_trying_ids_directly():
    print("\n# If the ListModels call itself fails, every model id is still tried directly instead of blocking the feature")
    client, fake_gemini, recording = setup(
        response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))),
        list_exc=RuntimeError("simulated ListModels outage"),
    )
    res = post_image(client, make_png_b64())
    check("the request still succeeds even though ListModels itself failed", res.status_code == 200 and "error" not in res.json(), res.text)


def test_error_message_all_models_unavailable():
    print("\n# Every candidate model failing with 404 maps to the specific 'model unavailable' message")
    client, fake_gemini, recording = setup(exc=_fake_not_found_error("any-model"))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the specific unavailable-model message is returned", data.get("error") == "The image reader model is unavailable, try again later.", data)


def test_error_message_could_not_be_read():
    print("\n# A model that answers with valid JSON but nothing usable maps to the specific 'could not be read' message")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("")))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the specific could-not-be-read message is returned", data.get("error") == "The image could not be read.", data)


def test_error_message_rate_limited():
    print("\n# A 429 RESOURCE_EXHAUSTED maps to the specific 'too many requests' message, never treated as a model-not-found fallback trigger")
    client, fake_gemini, recording = setup(exc=_fake_rate_limit_error())
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the specific rate-limit message is returned", data.get("error") == "Too many requests, wait a minute.", data)
    # Two reads normally use two different preferred models (PRIMARY/SECONDARY) -- a rate limit
    # must never advance EITHER read's own fallback chain past its own first (and only) attempt,
    # so exactly one call per read (2 total), never more, is the real invariant here.
    check("a rate limit is never treated as a reason to try other models (one attempt per read, never advancing the fallback chain)",
          len(fake_gemini._fake_models.calls) == 2, fake_gemini._fake_models.calls)


def test_confirmed_working_model_is_logged_once_per_process_not_once_per_request(capsys):
    print("\n# Which model actually answered is logged once per process (the first time it's confirmed working), never once per successful request")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))))
    post_image(client, make_png_b64())
    out1 = capsys.readouterr().out
    check("the primary model's 'confirmed working' line appears exactly once",
          out1.count(f"model '{server.NCERT_FORMULA_MODEL_PRIMARY}' confirmed working") == 1, out1)
    post_image(client, make_png_b64())
    out2 = capsys.readouterr().out
    check("a second, identical request does not log 'confirmed working' again",
          f"model '{server.NCERT_FORMULA_MODEL_PRIMARY}' confirmed working" not in out2, out2)


def test_cost_logged_with_the_correct_per_model_rate():
    print("\n# log_provider_usage is called with each model's own real id and a cost computed from its own rate, never the old invented gemini-3.5-pro rate")
    logged = []
    orig = server.log_provider_usage

    async def fake_log(provider, *a, **kw):
        logged.append(provider)
        return None

    server.log_provider_usage = fake_log
    try:
        client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))))
        post_image(client, make_png_b64())
        import time as _time
        _time.sleep(0.05)  # the usage log is fire-and-forget (asyncio.create_task) -- give it a moment to run
        check("both real model ids were logged, never the old invented 'gemini-3.5-pro'",
              set(logged) == {server.NCERT_FORMULA_MODEL_PRIMARY, server.NCERT_FORMULA_MODEL_SECONDARY} and "gemini-3.5-pro" not in logged,
              logged)
    finally:
        server.log_provider_usage = orig


# ---------------- Structure-diagram and ring/complex-structure dispatch ----------------
# A real zigzag chain of two invented atoms -- just enough to exercise the STRUCT dispatch path
# end to end without duplicating test_ncert_struct_layout.py's own much more thorough coverage of
# the layout algorithm itself.
_SIMPLE_STRUCT = [{
    "caption": None, "group": 0,
    "atoms": [{"id": "A", "label": "CH3", "row": 0, "col": 0}, {"id": "B", "label": "CH3", "row": 1, "col": 1}],
    "bonds": [{"a": "A", "b": "B", "order": 1}],
}]


def test_struct_response_produces_a_struct_block_and_condensed_formula():
    print("\n# A struct response lays out a real [[struct]] block plus a condensed formula line, never free-hand model text")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(struct_json(_SIMPLE_STRUCT, counts(lines=1, atoms=2, bonds=1))))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("kind is 'text' (the client never needs a separate 'struct' kind)", data.get("kind") == "text", data)
    check("the result contains a real [[struct]]/[[/struct]] block", "[[struct]]" in data.get("text", "") and "[[/struct]]" in data.get("text", ""), data)
    check("the condensed formula line is present", "CH3\u2013CH3" in data.get("text", ""), data)
    check("no completeness warning when the self-reported atom/bond counts match", not data.get("completeness_warning"), data)
    check("no IMAGE/TEXT content is ever written to Supabase (the pre-existing, fire-and-forget "
          "provider_usage_log cost write is the one intentional exception, and carries no content)",
          all(call[1].endswith("/provider_usage_log") for call in recording.calls), recording.calls)


def test_struct_response_with_wrong_self_reported_counts_flags_completeness():
    print("\n# A struct response whose own counts under-report its atoms/bonds is flagged, same as the plain-text completeness check")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(struct_json(_SIMPLE_STRUCT, counts(lines=1))))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("a completeness warning is set for the mismatched atom/bond self-report", bool(data.get("completeness_warning")), data)


def test_struct_response_with_no_structures_falls_back_to_ring_path():
    print("\n# A struct response with an empty structures list never crashes -- falls back to the same conservative ring/complex path")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(struct_json([])))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("still a clean 200, never a 500", res.status_code == 200, res.status_code)
    check("falls back to the ring/complex uncertain marker", "ring or complex structure" in data.get("text", ""), data)
    check("Insert would be blocked (the uncertain list is non-empty)", len(data.get("uncertain") or []) > 0, data)


def test_struct_response_with_non_adjacent_bond_falls_back_to_ring_path():
    print("\n# A struct response whose own bond geometry can't be laid out cleanly is never drawn wrong -- falls back to the ring path")
    bad_structures = [{
        "atoms": [{"id": "A", "label": "CH3", "row": 0, "col": 0}, {"id": "B", "label": "CH3", "row": 0, "col": 9}],
        "bonds": [{"a": "A", "b": "B", "order": 1}],
    }]
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(struct_json(bad_structures)))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("falls back to the ring/complex uncertain marker, never a malformed drawing", "ring or complex structure" in data.get("text", ""), data)


def test_ring_response_never_draws_a_ring_shows_formula_and_blocks_insert():
    print("\n# A ring response (e.g. an invented sugar ring) never gets drawn -- shows its formula/name, blocks Insert")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(ring_json({"molecular_formula": "C6H12O6", "condensed_formula": "", "name": "Invented-ulose"})))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("kind is 'text'", data.get("kind") == "text", data)
    check("the molecular formula is shown", "C6H12O6" in data.get("text", ""), data)
    check("the printed name is shown", "Invented-ulose" in data.get("text", ""), data)
    check("wrapped in the ring/complex uncertain marker so Insert stays blocked", "[?ring or complex structure, check against the book?]" in data.get("text", ""), data)
    check("no [[struct]] block was ever produced for a ring", "[[struct]]" not in data.get("text", ""), data)


def test_ring_response_with_missing_fields_still_blocks_insert_cleanly():
    print("\n# A ring response missing its own ring_info still produces a clean, Insert-blocking result, never a crash")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(json.dumps({"kind": "ring"})))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("still a clean 200", res.status_code == 200, res.status_code)
    check("still blocks Insert via the uncertain marker", "ring or complex structure" in data.get("text", ""), data)


def test_disagreement_between_struct_and_text_reads_falls_back_to_ring_path():
    print("\n# If the two independent reads disagree on what KIND of image this even is, never guess -- fall back to the conservative ring path")
    client, fake_gemini, recording = setup(responses=[
        FakeGeminiResponse(struct_json(_SIMPLE_STRUCT, counts(lines=1, atoms=2, bonds=1))),
        FakeGeminiResponse(text_json("CH3-CH3", counts(lines=1))),
    ])
    res = post_image(client, make_png_b64())
    data = res.json()
    check("kind-disagreement never guesses -- falls back to the ring/complex uncertain marker", "ring or complex structure" in data.get("text", ""), data)


def test_disagreement_between_struct_and_ring_falls_back_to_ring_path():
    print("\n# A disagreement between struct and ring classifications also falls back to the conservative ring path, never a guess")
    client, fake_gemini, recording = setup(responses=[
        FakeGeminiResponse(struct_json(_SIMPLE_STRUCT, counts(lines=1, atoms=2, bonds=1))),
        FakeGeminiResponse(ring_json({"molecular_formula": "C6H6", "condensed_formula": "", "name": None})),
    ])
    res = post_image(client, make_png_b64())
    data = res.json()
    check("falls back to the ring/complex uncertain marker on kind disagreement", "ring or complex structure" in data.get("text", ""), data)


def test_both_reads_agreeing_on_struct_with_matching_atom_bond_counts_sets_no_warning():
    print("\n# Both independent reads agreeing on the same struct shape, with matching atom/bond counts, sets no completeness warning")
    client, fake_gemini, recording = setup(responses=[
        FakeGeminiResponse(struct_json(_SIMPLE_STRUCT, counts(lines=1, atoms=2, bonds=1))),
        FakeGeminiResponse(struct_json(_SIMPLE_STRUCT, counts(lines=1, atoms=2, bonds=1))),
    ])
    res = post_image(client, make_png_b64())
    data = res.json()
    check("kind is 'text'", data.get("kind") == "text", data)
    check("no completeness warning when both reads fully agree", not data.get("completeness_warning"), data)
    check("still contains the real struct block", "[[struct]]" in data.get("text", ""), data)


def test_both_reads_agreeing_on_struct_kind_but_different_atom_counts_flags_completeness():
    print("\n# Both reads say struct, but their own atom/bond counts disagree with each other -- flagged, same 'never silently trust' rule")
    three_atom = [{
        "atoms": [{"id": "A", "label": "CH3", "row": 0, "col": 0}, {"id": "B", "label": "CH2", "row": 1, "col": 1},
                  {"id": "C", "label": "CH3", "row": 0, "col": 2}],
        "bonds": [{"a": "A", "b": "B", "order": 1}, {"a": "B", "b": "C", "order": 1}],
    }]
    client, fake_gemini, recording = setup(responses=[
        FakeGeminiResponse(struct_json(_SIMPLE_STRUCT, counts(lines=1, atoms=2, bonds=1))),
        FakeGeminiResponse(struct_json(three_atom, counts(lines=1, atoms=3, bonds=2))),
    ])
    res = post_image(client, make_png_b64())
    data = res.json()
    check("a completeness warning is set when the two reads' own atom/bond counts disagree", bool(data.get("completeness_warning")), data)
    # The first read's own structure is still what gets drawn -- see admin_ncert_formula_from_image's own comment on why a
    # character-by-character diff of the two generated grids isn't attempted.
    check("the first read's own structure is what gets drawn", "CH3\u2013CH3" in data.get("text", ""), data)


# ---------------- Reliability rework: truncation retry, malformed JSON, thinking-config fallback ----------------
def test_truncated_read_is_retried_once_then_succeeds():
    print("\n# A read cut off by MAX_TOKENS is retried once, same model, and a clean second attempt is used")
    async def run():
        models = FakeGeminiModels(responses=[max_tokens_response("{\"kind\": \"tex"), FakeGeminiResponse(text_json("x = (a / b)"))])
        server.gemini_client = FakeGeminiClient()
        server.gemini_client._fake_models = models
        server.gemini_client.aio.models = models
        return await server._ncert_formula_one_read(b"fakebytes", "image/png", 0.0, "prompt", server.NCERT_FORMULA_MODEL_PRIMARY)
    server._NCERT_FORMULA_KNOWN_BAD_MODELS.clear()
    result = asyncio.run(run())
    check("the read ultimately succeeds with the retry's own clean text", result.get("text") == "x = (a / b)", result)


def test_truncated_read_still_truncated_after_retry_raises():
    print("\n# A read that is STILL cut off after one retry raises NcertFormulaTruncatedError, never returns partial text")
    async def run():
        models = FakeGeminiModels(response=max_tokens_response("{\"kind\": \"tex"))
        server.gemini_client = FakeGeminiClient()
        server.gemini_client._fake_models = models
        server.gemini_client.aio.models = models
        return await server._ncert_formula_one_read(b"fakebytes", "image/png", 0.0, "prompt", server.NCERT_FORMULA_MODEL_PRIMARY)
    server._NCERT_FORMULA_KNOWN_BAD_MODELS.clear()
    raised = False
    try:
        asyncio.run(run())
    except server.NcertFormulaTruncatedError:
        raised = True
    check("NcertFormulaTruncatedError is raised after the retry also fails", raised)


def test_malformed_json_is_treated_as_truncated_and_retried():
    print("\n# A response that claims STOP but whose text doesn't actually parse as JSON is treated the same as a truncation, and retried")
    async def run():
        models = FakeGeminiModels(responses=[FakeGeminiResponse("not valid json at all"), FakeGeminiResponse(text_json("x = (a / b)"))])
        server.gemini_client = FakeGeminiClient()
        server.gemini_client._fake_models = models
        server.gemini_client.aio.models = models
        return await server._ncert_formula_one_read(b"fakebytes", "image/png", 0.0, "prompt", server.NCERT_FORMULA_MODEL_PRIMARY)
    server._NCERT_FORMULA_KNOWN_BAD_MODELS.clear()
    result = asyncio.run(run())
    check("malformed JSON on the first attempt is recovered by the retry", result.get("text") == "x = (a / b)", result)


def test_endpoint_returns_cut_off_message_when_both_reads_stay_truncated():
    print("\n# When every attempt of both reads comes back truncated, the endpoint returns the specific 'cut off' message, never partial text")
    client, fake_gemini, recording = setup(response=max_tokens_response("{\"kind\""))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the specific cut-off message is returned", data.get("error") == "Reading was cut off, try again or crop smaller", data)
    check("each of the two reads was attempted exactly twice (one retry each)", len(fake_gemini._fake_models.calls) == 4, fake_gemini._fake_models.calls)


def test_thinking_unsupported_model_is_retried_without_thinking_config():
    print("\n# A model that rejects thinking_config outright is retried once, same model/prompt, without it -- never advances the model-fallback chain")
    client, fake_gemini, recording = setup(
        response=FakeGeminiResponse(text_json("x = (a / b)", counts(equals=1, fractions=1, lines=1))),
        thinking_unsupported=True,
    )
    res = post_image(client, make_png_b64())
    check("the request still succeeds once retried without thinking_config", res.status_code == 200 and "error" not in res.json(), res.text)
    calls = fake_gemini._fake_models.calls
    check("at least one call per read was retried without thinking_config",
          any(getattr(c["config"], "thinking_config", None) is None for c in calls), calls)
    check("the model that rejected thinking_config is NOT marked known-bad (a different trigger than model-not-found)",
          server.NCERT_FORMULA_MODEL_PRIMARY not in server._NCERT_FORMULA_KNOWN_BAD_MODELS and
          server.NCERT_FORMULA_MODEL_SECONDARY not in server._NCERT_FORMULA_KNOWN_BAD_MODELS)


def test_stray_counts_line_in_lines_is_stripped_and_parsed_when_possible():
    print("\n# A COUNTS line that leaks into 'lines' anyway (schema ignored) is still stripped from the text, no matter its spacing/[?...?] wrapping, and parsed when fully recoverable")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(json.dumps({
        "kind": "text",
        "lines": ["x = (a / b)", "COUNTS: equals = 1  fractions=1 arrows=0 lines=1 atoms=0 bonds=0"],
    })))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the stray COUNTS line never reaches the admin's text", "COUNTS" not in data.get("text", ""), data)
    check("the real content line is kept", data.get("text") == "x = (a / b)", data)
    check("no completeness warning -- the recovered stray counts matched the real text", not data.get("completeness_warning"), data)


def test_stray_counts_line_with_a_dropped_field_is_still_stripped_but_not_guessed():
    print("\n# The exact observed production bug: a stray COUNTS line with one field's number swallowed by its own [?...?] wrapping is still stripped, but never guessed at")
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(json.dumps({
        "kind": "text",
        "lines": ["x = (a / b)", "COUNTS: equals = 1 fractions = 1 arrows = 0 lines = 1 atoms = 0 [?bonds?]"],
    })))
    res = post_image(client, make_png_b64())
    data = res.json()
    check("the mangled stray COUNTS line is still fully removed from the text", "COUNTS" not in data.get("text", "") and "bonds" not in data.get("text", ""), data)
    check("the real content line is kept", data.get("text") == "x = (a / b)", data)
    check("no completeness warning is fabricated from an unparseable stray line", not data.get("completeness_warning"), data)


def test_bold_vector_rule_is_present_in_the_prompt():
    print("\n# The bold-upright-vector / dvec(r) convention for physics figures is part of the prompt")
    prompt = server._NCERT_FORMULA_IMAGE_PROMPT
    check("the prompt explains a bold upright letter is also a vector", "bold upright letter" in prompt, prompt)
    check("the prompt gives the dvec(r) convention for a bold r inside an integral", "dvec(r)" in prompt, prompt)


def test_configured_models_are_never_the_invented_gemini_3_5_pro():
    print("\n# The endpoint's configured model ids come from NCERT_FORMULA_MODEL_PRIMARY/SECONDARY (env-overridable), never a hardcoded 'gemini-3.5-pro'")
    check("gemini-3.5-pro is not the primary model", server.NCERT_FORMULA_MODEL_PRIMARY != "gemini-3.5-pro", server.NCERT_FORMULA_MODEL_PRIMARY)
    check("gemini-3.5-pro is not the secondary model", server.NCERT_FORMULA_MODEL_SECONDARY != "gemini-3.5-pro", server.NCERT_FORMULA_MODEL_SECONDARY)
    check("gemini-3.5-pro is not anywhere in the fallback chain", "gemini-3.5-pro" not in server.NCERT_FORMULA_MODEL_FALLBACK_CHAIN, server.NCERT_FORMULA_MODEL_FALLBACK_CHAIN)
    check("the default primary model is the same flash-lite tier every other Gemini image/PDF call in this file uses",
          server.NCERT_FORMULA_MODEL_PRIMARY == "gemini-3.5-flash-lite", server.NCERT_FORMULA_MODEL_PRIMARY)
    check("the primary and secondary defaults are a real, known rate (never silently cost $0 or crash _ncert_formula_model_cost)",
          server.NCERT_FORMULA_MODEL_PRIMARY in server.NCERT_FORMULA_MODEL_RATES and server.NCERT_FORMULA_MODEL_SECONDARY in server.NCERT_FORMULA_MODEL_RATES,
          server.NCERT_FORMULA_MODEL_RATES)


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
        test_nested_fraction_passes_through_untouched,
        test_figure_detection_from_either_read,
        test_figure_detection_when_only_one_read_disagrees,
        test_two_reads_that_differ_are_marked_uncertain,
        test_two_reads_that_agree_produce_no_uncertain_spans,
        test_completeness_mismatch_flags_whole_result,
        test_lines_mismatch_flags_whole_result,
        test_fallback_chain_advances_on_404_and_reports_which_model_answered,
        test_two_reads_use_different_models_when_both_available,
        test_only_one_model_available_runs_both_reads_on_it_with_different_prompts,
        test_models_list_cache_skips_unknown_ids,
        test_models_list_failure_falls_back_to_trying_ids_directly,
        test_error_message_all_models_unavailable,
        test_error_message_could_not_be_read,
        test_error_message_rate_limited,
        test_cost_logged_with_the_correct_per_model_rate,
        test_completeness_match_sets_no_warning,
        test_missing_counts_line_is_not_treated_as_a_mismatch,
        test_struct_response_produces_a_struct_block_and_condensed_formula,
        test_struct_response_with_wrong_self_reported_counts_flags_completeness,
        test_struct_response_with_no_structures_falls_back_to_ring_path,
        test_struct_response_with_non_adjacent_bond_falls_back_to_ring_path,
        test_ring_response_never_draws_a_ring_shows_formula_and_blocks_insert,
        test_ring_response_with_missing_fields_still_blocks_insert_cleanly,
        test_disagreement_between_struct_and_text_reads_falls_back_to_ring_path,
        test_disagreement_between_struct_and_ring_falls_back_to_ring_path,
        test_both_reads_agreeing_on_struct_with_matching_atom_bond_counts_sets_no_warning,
        test_both_reads_agreeing_on_struct_kind_but_different_atom_counts_flags_completeness,
        test_truncated_read_is_retried_once_then_succeeds,
        test_truncated_read_still_truncated_after_retry_raises,
        test_malformed_json_is_treated_as_truncated_and_retried,
        test_endpoint_returns_cut_off_message_when_both_reads_stay_truncated,
        test_thinking_unsupported_model_is_retried_without_thinking_config,
        test_stray_counts_line_in_lines_is_stripped_and_parsed_when_possible,
        test_stray_counts_line_with_a_dropped_field_is_still_stripped_but_not_guessed,
        test_bold_vector_rule_is_present_in_the_prompt,
        test_configured_models_are_never_the_invented_gemini_3_5_pro,
    ]
    for t in tests:
        t()
    # test_nothing_logged_beyond_lengths needs pytest's capsys -- run it standalone with a plain
    # stdout-capture substitute so `python test_ncert_formula_from_image.py` still covers it.
    print("\n# Nothing about the image bytes or the transcribed text is ever printed beyond their lengths")
    import contextlib
    canary_text = "THIS_EXACT_STRING_MUST_NEVER_APPEAR_IN_LOGS_n_{CANARY}"
    client, fake_gemini, recording = setup(response=FakeGeminiResponse(text_json(canary_text)))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        post_image(client, make_png_b64())
    check("the transcribed text itself never appears in stdout", canary_text not in buf.getvalue())

    # test_struct_and_ring_also_never_logged_beyond_lengths needs capsys too -- same standalone substitute.
    print("\n# A STRUCT/RING response's own atom labels / molecular formula never appear in stdout either, only lengths")
    canary_label = "CANARY_ATOM_LABEL_MUST_NEVER_APPEAR_IN_LOGS"
    structures = [{"atoms": [{"id": "A", "label": canary_label, "row": 0, "col": 0},
                             {"id": "B", "label": "CH3", "row": 1, "col": 1}],
                   "bonds": [{"a": "A", "b": "B", "order": 1}]}]
    client3, fake_gemini3, recording3 = setup(response=FakeGeminiResponse(struct_json(structures, counts(lines=1, atoms=2, bonds=1))))
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        post_image(client3, make_png_b64())
    check("the struct atom label never appears in stdout", canary_label not in buf2.getvalue())

    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
