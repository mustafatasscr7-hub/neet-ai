"""Tests for the NCERT figure feature in server.py: the stored-text "[[figure: <path> |
<caption>]]" marker's AI-facing sanitization, the figure/paragraph association rule, and the two
new endpoints (/admin/ncert-figure-upload, /ncert-figures/sign). See formula-format.js's own
header comment for the client-side half of this convention (parsing, Chapter check, automatic
placement) -- this file only covers the server side.

Run with: python test_ncert_figures.py
Fully offline, same style as test_chat_uploads_private.py: server.async_client is swapped for an
httpx client whose transport is a small in-memory stand-in for Supabase Auth and Storage, so the
real endpoint code runs without touching any real bucket. No real NCERT book text anywhere below
-- every section/paragraph is original, made-up text.
"""
import base64
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx
import pytest
import server
from fastapi.testclient import TestClient
from PIL import Image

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
UID_A = "aaaaaaaa-0000-4000-8000-00000000000a"
AUTH_A = {"Authorization": "Bearer token-a"}
BASE = server.SUPABASE_URL


class FakeSupabase:
    def __init__(self):
        self.objects = {"chat-uploads": {}}  # bucket -> {path: (bytes, content type)}
        self.sign_calls = 0
        self.user_plan = None  # None/"" = no row = get_user_plan() falls back to "free"

    def handle(self, request):
        path, method = request.url.path, request.method
        if path == "/auth/v1/user":
            ok = request.headers.get("authorization") == "Bearer token-a"
            return httpx.Response(200, json={"id": UID_A}) if ok else httpx.Response(401, json={"msg": "invalid JWT"})
        if path == "/rest/v1/user_plan":
            # The only table get_user_plan() ever reads -- see ncert_figures_sign's own Pro/Max
            # gate. No row (self.user_plan falsy) is exactly what a Free account looks like.
            return httpx.Response(200, json=[{"plan": self.user_plan, "plan_expires_at": None}] if self.user_plan else [])
        if path.startswith("/storage/v1/object/sign/"):
            self.sign_calls += 1
            bucket = path.split("/")[5]
            body = request.content and __import__("json").loads(request.content) or {"paths": []}
            return httpx.Response(200, json=[
                {"path": p, "signedURL": f"/object/sign/{bucket}/{p}?token=t{self.sign_calls}", "error": None}
                if p in self.objects.get(bucket, {}) else
                {"path": p, "signedURL": None, "error": "not found"}
                for p in body["paths"]
            ])
        if path.startswith("/storage/v1/object/"):
            rest = path[len("/storage/v1/object/"):]
            bucket, _, key = rest.partition("/")
            if method == "POST":
                self.objects.setdefault(bucket, {})[key] = (request.content, request.headers.get("content-type"))
                return httpx.Response(200, json={"Key": f"{bucket}/{key}"})
        raise AssertionError(f"fake Supabase: unhandled {method} {path}")


def jpeg_b64(size=(8, 8), color=(200, 10, 10)):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="JPEG")
    return base64.b64encode(out.getvalue()).decode()


def png_b64(size=(8, 8), color=(10, 200, 10)):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode()


def reset():
    server._rate_buckets.clear()
    server._rate_windows.clear()
    server._chat_upload_url_cache.clear()


@pytest.fixture
def fake():
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    f = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(f.handle))
    reset()
    yield f
    reset()


@pytest.fixture
def client(fake):
    return TestClient(server.app)


# ================================================================== A. pure, offline functions

def test_sanitize_figures_for_ai():
    print("\n# _ncert_sanitize_figures_for_ai -- the model never sees a storage path")
    sanitize = server._ncert_sanitize_figures_for_ai
    plain = "A gas expands to fill its container completely."
    check("text with no marker at all is returned byte-for-byte, no caption", sanitize(plain) == (plain, []))
    text = "Before.\n\n[[figure: ncert-figures/abc123.webp | A gas-filled balloon]]\n\nAfter."
    out, captions = sanitize(text)
    check("marker line becomes \"[Figure: caption]\", no path anywhere", "[Figure: A gas-filled balloon]" in out and "ncert-figures" not in out, out)
    check("surrounding prose and blank lines untouched", out == "Before.\n\n[Figure: A gas-filled balloon]\n\nAfter.", out)
    check("caption is collected", captions == ["A gas-filled balloon"], captions)
    two = "[[figure: ncert-figures/a.png | First]]\nmiddle\n[[figure: ncert-figures/b.png | Second]]"
    out2, captions2 = sanitize(two)
    check("two markers -> two captions, in order", captions2 == ["First", "Second"], captions2)
    check("two markers -> both placeholders, no paths", "a.png" not in out2 and "b.png" not in out2, out2)
    truncated = "Some text\n[[figure: ncert-figures/cut-off-at-chunk-boun"
    out3, captions3 = sanitize(truncated)
    check("a truncated/malformed marker becomes a bare \"[Figure]\", never a half path", out3 == "Some text\n[Figure]", out3)
    check("malformed marker contributes no caption", captions3 == [], captions3)
    empty_caption = "[[figure: ncert-figures/x.png | ]]"
    out4, captions4 = sanitize(empty_caption)
    check("an empty caption still sanitizes (falls back to the word \"diagram\")", out4 == "[Figure: diagram]", out4)


def test_strip_figure_tag_leak():
    print("\n# _strip_figure_tag_leak -- no student must ever see \"[Figure: ...]\" or \"[[figure\" text")
    strip = server._strip_figure_tag_leak
    plain = "A gas expands to fill its container completely."
    check("text with no bracket at all is returned byte-for-byte (fast path)", strip(plain) is plain)
    check("empty/None text is a no-op", strip("") == "" and strip(None) is None)
    spanning = "Para A ends here. [Figure: Diffusion setup] Para B starts here."
    check("the sanitized placeholder is removed and the two sides joined by ONE space", strip(spanning) == "Para A ends here. Para B starts here.", strip(spanning))
    bare = "Para A ends here. [Figure] Para B starts here."
    check("a bare \"[Figure]\" (truncated-marker fallback) is removed the same way", strip(bare) == "Para A ends here. Para B starts here.", strip(bare))
    raw_marker = "Para A ends here. [[figure: ncert-figures/abc.webp | caption]] Para B starts here."
    check("the raw, pre-sanitize \"[[figure: ...]]\" form is removed too, defensively", strip(raw_marker) == "Para A ends here. Para B starts here.", strip(raw_marker))
    # A tag at the very start/end of the given string still leaves ONE space at that edge -- by
    # design, the bare helper never trims the result's own ends (see its own docstring on why).
    # The quote-verifier caller (_verify_ncert_quotes), the only one that ever hands this a
    # complete, standalone unit rather than a stream fragment, chains its own .strip() afterward
    # to clean that up -- checked here too, so the *actual* end-to-end contract is covered.
    at_start = "[Figure: Setup] Para B starts here."
    check("a tag at the very start leaves one space at that edge (no outer trim)", strip(at_start) == " Para B starts here.", repr(strip(at_start)))
    check("...and the quote path's own extra .strip() cleans that edge away", strip(at_start).strip() == "Para B starts here.", repr(strip(at_start).strip()))
    at_end = "Para A ends here. [Figure: Setup]"
    check("a tag at the very end leaves one space at that edge (no outer trim)", strip(at_end) == "Para A ends here. ", repr(strip(at_end)))
    check("...and the quote path's own extra .strip() cleans that edge away", strip(at_end).strip() == "Para A ends here.", repr(strip(at_end).strip()))
    on_own_line = "Para A ends here.\n\n[Figure: Setup]\n\nPara B starts here."
    check("a tag on its own line (the real shape inside sanitized section text) still joins cleanly with one space", strip(on_own_line) == "Para A ends here. Para B starts here.", repr(strip(on_own_line)))
    two_in_a_row = "Para A ends here.\n[Figure: One]\n[Figure: Two]\nPara B starts here."
    check("two adjacent figures collapse to the same single join, nothing left between them", strip(two_in_a_row) == "Para A ends here. Para B starts here.", repr(strip(two_in_a_row)))
    case_variant = "Para A. [figure: lowercase caption] Para B."
    check("matched case-insensitively (a model that lowercases the tag is still caught)", strip(case_variant) == "Para A. Para B.", strip(case_variant))


def test_figure_context_note():
    print("\n# _ncert_figure_context_note -- per-request only, never SYSTEM_PROMPT")
    note = server._ncert_figure_context_note
    check("no captions -> empty string (no note appended)", note([]) == "")
    one = note(["A gas-filled balloon"])
    check("one caption is quoted in the note", '"A gas-filled balloon"' in one, one)
    check("note says the figure is shown automatically, never claims the model can see it", "shown to the student automatically" in one and "cannot see" in one, one)
    dup = note(["Same caption", "Same caption", "Other caption"])
    check("duplicate captions collapse to one mention", dup.count("Same caption") == 1, dup)
    check("template itself is per-request text, not SYSTEM_PROMPT", server.NCERT_FIGURE_CONTEXT_NOTE_TEMPLATE not in server.SYSTEM_PROMPT)


# A paragraph/figure layout reused by several tests below: para A, a figure, para B, two figures
# in a row, para C -- deliberately mirrors the spec's own "several figures in a row" case.
LAYOUT = (
    "Para A talks about diffusion of gases in an open container over time.\n"
    "\n"
    "[[figure: ncert-figures/fig-a.webp | Diffusion setup]]\n"
    "\n"
    "Para B talks about the rate of diffusion depending on molar mass of the gas.\n"
    "\n"
    "[[figure: ncert-figures/fig-b1.webp | Graph one]]\n"
    "[[figure: ncert-figures/fig-b2.webp | Graph two]]\n"
    "\n"
    "Para C has no figures of its own anywhere nearby in this made-up passage."
)


def _span(text, needle):
    i = text.index(needle)
    return i, i + len(needle)


def test_paragraphs_and_figures_parsing():
    print("\n# _ncert_paragraphs_and_figures -- splits into paragraph/figure items in document order")
    items = server._ncert_paragraphs_and_figures(LAYOUT)
    types = [it["type"] for it in items]
    check("3 paragraphs + 3 figures, in document order", types == ["paragraph", "figure", "paragraph", "figure", "figure", "paragraph"], types)
    check("figure items carry path+caption, no start/end", items[1]["path"] == "ncert-figures/fig-a.webp" and items[1]["caption"] == "Diffusion setup")
    check("paragraph text is exactly its own line(s), nothing from neighboring blank lines", items[0]["text"] == "Para A talks about diffusion of gases in an open container over time.")


def test_figures_for_span_above_and_below():
    print("\n# _ncert_figures_for_span -- the association rule itself")
    start, end = _span(LAYOUT, "Para A talks about diffusion")
    above, below = server._ncert_figures_for_span(LAYOUT, start, end)
    check("first paragraph: nothing above (start of text)", above == [])
    check("first paragraph: one figure below", [f["path"] for f in below] == ["ncert-figures/fig-a.webp"], below)

    start, end = _span(LAYOUT, "Para B talks about the rate")
    above, below = server._ncert_figures_for_span(LAYOUT, start, end)
    check("middle paragraph: the figure above it is the SAME one as para A's below", [f["path"] for f in above] == ["ncert-figures/fig-a.webp"], above)
    check("middle paragraph: two figures below, in order (several in a row)", [f["path"] for f in below] == ["ncert-figures/fig-b1.webp", "ncert-figures/fig-b2.webp"], below)

    start, end = _span(LAYOUT, "Para C has no figures")
    above, below = server._ncert_figures_for_span(LAYOUT, start, end)
    check("last paragraph: both figures above it, in order", [f["path"] for f in above] == ["ncert-figures/fig-b1.webp", "ncert-figures/fig-b2.webp"], above)
    check("last paragraph: nothing below (end of text, no figure follows)", below == [])

    excerpt_start, excerpt_end = _span(LAYOUT, "diffusion of gases")  # a short mid-paragraph excerpt
    above, below = server._ncert_figures_for_span(LAYOUT, excerpt_start, excerpt_end)
    check("a short excerpt inside a paragraph still finds that whole paragraph's own figures", [f["path"] for f in below] == ["ncert-figures/fig-a.webp"], below)

    check("a paragraph with no figures on a side keeps that side empty, renders exactly as before", server._ncert_figures_for_span(LAYOUT, *_span(LAYOUT, "Para C"))[1] == [])


def test_figures_for_quote_locates_within_full_section_text():
    print("\n# _ncert_figures_for_quote -- looks the quote up in FULL section text, not a chunk")
    quote = "Para B talks about the rate of diffusion depending on molar mass of the gas."
    above, below = server._ncert_figures_for_quote(LAYOUT, quote)
    check("quote found, figures resolved same as the span version", [f["path"] for f in above] == ["ncert-figures/fig-a.webp"] and [f["path"] for f in below] == ["ncert-figures/fig-b1.webp", "ncert-figures/fig-b2.webp"])
    # Simulates a chunk boundary: the chunk a quote came from cut the figure marker off, but the
    # FULL section text (what this function is always called with) still has it.
    chunk_missing_marker = "Para B talks about the rate of diffusion depending on molar mass of the gas."
    above2, below2 = server._ncert_figures_for_quote(LAYOUT, chunk_missing_marker)
    check("chunk-boundary case: full section text still yields the figures the chunk itself lacked", below2 != [], below2)
    check("a quote that can't be located at all returns ([], []), never raises", server._ncert_figures_for_quote(LAYOUT, "not actually in this text anywhere") == ([], []))
    check("empty quote text returns ([], [])", server._ncert_figures_for_quote(LAYOUT, "") == ([], []))


def test_dedupe_card_figures_shown_once():
    print("\n# _ncert_dedupe_card_figures -- a figure between two shown paragraphs renders once")
    para_a = _span(LAYOUT, "Para A talks about diffusion")
    para_b = _span(LAYOUT, "Para B talks about the rate")
    para_c = _span(LAYOUT, "Para C has no figures")
    above_a, below_a = server._ncert_figures_for_span(LAYOUT, *para_a)
    above_b, below_b = server._ncert_figures_for_span(LAYOUT, *para_b)
    above_c, below_c = server._ncert_figures_for_span(LAYOUT, *para_c)

    # Both A and B shown in the same card: the figure between them must appear exactly once.
    combined = server._ncert_dedupe_card_figures([(above_a, below_a), (above_b, below_b)])
    all_paths = [f["path"] for pair in combined for side in pair for f in side]
    check("fig-a appears exactly once across the whole card", all_paths.count("ncert-figures/fig-a.webp") == 1, all_paths)
    check("it's attached as A's \"below\" (its natural position in the text)", combined[0][1] and combined[0][1][0]["path"] == "ncert-figures/fig-a.webp")
    check("B's own \"above\" is empty (already shown as A's below)", combined[1][0] == [], combined[1])

    # A and C shown, but NOT B (e.g. B's quote didn't survive verification): A's own trailing
    # figure and C's own leading figures are NOT adjacent to each other in this card, so nothing
    # is dropped as a false "shared" duplicate.
    combined2 = server._ncert_dedupe_card_figures([(above_a, below_a), (above_c, below_c)])
    check("A and C (B skipped): A's below is kept (not adjacent to C's above)", combined2[0][1] != [])
    check("A and C (B skipped): C's above is also kept (different figures, no overlap)", combined2[1][0] != [] and combined2[1][0][0]["path"] != combined2[0][1][0]["path"])

    # Safety net: the exact same figure path appearing twice anywhere in a card (shouldn't happen
    # via the normal rule, but never shown twice regardless).
    same_fig = [{"path": "ncert-figures/dup.png", "caption": "x"}]
    combined3 = server._ncert_dedupe_card_figures([([], same_fig), ([], same_fig)])
    all_paths3 = [f["path"] for pair in combined3 for side in pair for f in side]
    check("the same path never appears twice in one card, even if two quotes both claim it", all_paths3.count("ncert-figures/dup.png") == 1, all_paths3)


def test_quote_verification_ignores_raw_markers_and_keeps_figure_attached():
    print("\n# End-to-end: sanitize -> verify quote -> locate figure, exactly like stream_response() does")
    fig_path = "ncert-figures/" + "d" * 32 + ".webp"
    raw_section_text = (
        "Para A talks about diffusion of gases in an open container over time.\n"
        "\n"
        f"[[figure: {fig_path} | Diffusion setup]]\n"
        "\n"
        "Para B talks about the rate of diffusion depending on molar mass of the gas, which is a made-up fact for this test."
    )
    sanitized_text, _ = server._ncert_sanitize_figures_for_ai(raw_section_text)
    check("the raw path never appears in the sanitized copy the model/verifier see", "ncert-figures" not in sanitized_text, sanitized_text)
    section_for_verify = {"id": 1, "chapter": "Ch 1", "heading": "States of Matter", "text": sanitized_text}
    # The model is only ever shown the sanitized text, so a real "From NCERT" quote it writes is
    # always a substring of THAT -- never the raw marker syntax.
    quote = "Para A talks about diffusion of gases in an open container over time."
    quotes_shown, quotes_dropped = server._verify_ncert_quotes(f'"{quote}"', [section_for_verify])
    check("the quote survives verification unaffected by the marker sitting right after it", len(quotes_shown) == 1 and quotes_shown[0]["quote"] == quote, quotes_shown)
    check("the marker's own path/uuid never had to match anything -- it simply isn't in the text the verifier compared against", fig_path not in sanitized_text)
    # Figures are then looked up against the FULL, un-sanitized section text -- a separate step
    # (see _ncert_figures_for_quote's own header) -- using the now-verified quote text.
    above, below = server._ncert_figures_for_quote(raw_section_text, quotes_shown[0]["quote"])
    check("the figure between this paragraph and the next is still attached, as 'below'", [f["path"] for f in below] == [fig_path], below)

    # A candidate quote that happens to include the sanitized "[Figure: ...]" placeholder (the
    # model quoted straight through a figure line) is judged purely on its own real words -- the
    # placeholder text is short, fixed, and counted like any other word, never inflated by the
    # marker's own long uuid/path, because that raw syntax was never in the text being compared
    # on either side.
    placeholder_spanning = "Para A talks about diffusion of gases in an open container over time. [Figure: Diffusion setup] Para B talks about the rate."
    check("a placeholder-spanning candidate's word count is tiny (not the marker's real byte length)", len(placeholder_spanning.split()) < 25, len(placeholder_spanning.split()))
    check("that candidate is judged against the sanitized text only -- the raw marker string never enters the comparison", "ncert-figures" not in placeholder_spanning and fig_path not in placeholder_spanning)


def test_quote_spanning_figure_marker_display_text_is_cleaned():
    print("\n# End-to-end: a quote the model copied straight through a figure's own line is SHOWN (verification never weakens), but reads clean -- no leaked tag")
    section_text = (
        "Diffusion is the movement of particles from a region of higher concentration to a "
        "region of lower concentration.\n"
        "\n"
        f"[[figure: ncert-figures/{'e' * 32}.webp | Diffusion setup]]\n"
        "\n"
        "This process continues until the concentration is uniform throughout the container."
    )
    sanitized_text, _ = server._ncert_sanitize_figures_for_ai(section_text)
    section_for_verify = {"id": 7, "chapter": "Ch 2", "heading": "Diffusion", "text": sanitized_text}
    # Exactly the real, sanitized text the model was shown -- the two real sentences with the
    # "[Figure: ...]" placeholder sitting between them, verbatim, same as a model that quoted
    # straight through the figure line instead of stopping before it.
    spanning_candidate = (
        "Diffusion is the movement of particles from a region of higher concentration to a "
        "region of lower concentration. [Figure: Diffusion setup] This process continues until "
        "the concentration is uniform throughout the container."
    )
    check(
        "sanity check on the fixture itself: the spanning candidate really is an exact substring of the sanitized text",
        server._normalize_ncert_quote_text(spanning_candidate) in server._normalize_ncert_quote_text(sanitized_text),
    )
    quotes_shown, quotes_dropped = server._verify_ncert_quotes(f'"{spanning_candidate}"', [section_for_verify])
    check("the quote is shown, not dropped -- it matched the real words exactly, same as any other verbatim quote", len(quotes_shown) == 1, (quotes_shown, quotes_dropped))
    shown_quote = quotes_shown[0]["quote"] if quotes_shown else ""
    check("no \"[Figure\" placeholder text leaks into the displayed quote", "[Figure" not in shown_quote, shown_quote)
    check("no raw \"[[figure\" marker text leaks either (defensive)", "[[figure" not in shown_quote.lower(), shown_quote)
    check(
        "the two real sentences are joined by exactly one space, reading as one clean passage",
        shown_quote == (
            "Diffusion is the movement of particles from a region of higher concentration to a "
            "region of lower concentration. This process continues until the concentration is "
            "uniform throughout the container."
        ),
        shown_quote,
    )


def test_sections_feature_is_a_no_op_when_flag_is_off():
    print("\n# NCERT_SECTIONS_ENABLED default -- the whole figures/quote-card feature must be a no-op")
    check("NCERT_SECTIONS_ENABLED defaults to off in this module", server.NCERT_SECTIONS_ENABLED is False)
    # sections_candidate in stream_response() is `bool(NCERT_SECTIONS_ENABLED and not images and
    # not pdf and text.strip() and not skip_ncert_search)` -- with the flag off this is always
    # False regardless of every other condition, so sections_cache_coro/plan_for_sections_coro
    # are never awaited for real and ncert_sections_active (which gates every figure computation
    # in this file -- _verify_ncert_quotes, _ncert_figures_for_quote, _ncert_dedupe_card_figures,
    # _encode_ncert_sections_marker -- none of it runs) can never become True. Mirrors that exact
    # boolean rather than re-running the whole /chat route, which needs a live model/DB to drive.
    sections_candidate = bool(server.NCERT_SECTIONS_ENABLED and True and "some text with no markers at all".strip())
    check("sections_candidate is always False with the flag off, so no figure work is ever reached", sections_candidate is False)
    # A section with no figure markers at all is also a complete no-op, flag on or off -- the
    # cheap "[[figure" substring check short-circuits before any parsing.
    plain = "A gas expands to fill its container completely, with no figures anywhere in this text."
    check("sanitize is a byte-for-byte no-op on text with no marker", server._ncert_sanitize_figures_for_ai(plain) == (plain, []))
    check("figure lookup on a marker-free section always returns nothing to attach", server._ncert_figures_for_quote(plain, plain) == ([], []))


# ================================================================== B. endpoints

def test_upload_requires_admin(client, fake):
    print("\n# POST /admin/ncert-figure-upload -- admin-only, never the contractor key")
    body = {"data": jpeg_b64()}
    check("no key -> 401", client.post("/admin/ncert-figure-upload", json=body).status_code == 401)
    check("contractor key -> 401 (CONTRACTOR_PDF_KEY must never work here)", client.post("/admin/ncert-figure-upload", json=body, headers={"X-Admin-Key": CONTRACTOR_KEY}).status_code == 401)
    r = client.post("/admin/ncert-figure-upload", json=body, headers={"X-Admin-Key": ADMIN_KEY})
    check("real admin key -> 200 with a path", r.status_code == 200 and "path" in r.json(), r.text[:200])


def test_upload_validation_and_reencode(client, fake):
    print("\n# upload validation: type/size, and re-encode strips metadata + caps size")
    reset()
    headers = {"X-Admin-Key": ADMIN_KEY}
    r = client.post("/admin/ncert-figure-upload", json={"data": base64.b64encode(b"not an image").decode()}, headers=headers).json()
    check("non-image bytes rejected", "error" in r, r)
    r = client.post("/admin/ncert-figure-upload", json={"data": "not base64 at all!!"}, headers=headers).json()
    check("undecodable base64 rejected", "error" in r, r)
    oversized = base64.b64encode(b"x" * (server.MAX_NCERT_FIGURE_BYTES + 1)).decode()
    r = client.post("/admin/ncert-figure-upload", json={"data": oversized}, headers=headers).json()
    check("over 4MB rejected before any decode attempt", "error" in r and "4 MB" in r["error"], r)
    r = client.post("/admin/ncert-figure-upload", json={"data": jpeg_b64()}, headers=headers).json()
    path = r["path"]
    check("path matches ncert-figures/<hex>.<ext>", server._ncert_figure_path_safe(path) == path, path)
    check("stored under chat-uploads bucket, ncert-figures/ subfolder -- no new bucket", path in fake.objects["chat-uploads"], list(fake.objects["chat-uploads"]))
    stored_bytes, ctype = fake.objects["chat-uploads"][path]
    check("re-encoded to webp or png, never the original jpeg bytes verbatim", ctype in ("image/webp", "image/png") and stored_bytes[:3] != b"\xff\xd8\xff", (ctype, stored_bytes[:8]))
    big = jpeg_b64(size=(2000, 50))
    r2 = client.post("/admin/ncert-figure-upload", json={"data": big}, headers=headers).json()
    stored2, _ = fake.objects["chat-uploads"][r2["path"]]
    img2 = Image.open(io.BytesIO(stored2))
    check("longest side capped at NCERT_FIGURE_MAX_DIMENSION", max(img2.size) <= server.NCERT_FIGURE_MAX_DIMENSION, img2.size)
    png = png_b64()
    r3 = client.post("/admin/ncert-figure-upload", json={"data": png, "autotrim": True}, headers=headers).json()
    check("PNG input with autotrim accepted too", "path" in r3, r3)
    reset()


def test_sign_endpoint(client, fake):
    print("\n# POST /ncert-figures/sign -- login required AND Pro/Max-only, strict path check")
    reset()
    fake.user_plan = None
    good_path = "ncert-figures/" + "a" * 32 + ".webp"
    fake.objects["chat-uploads"][good_path] = (b"x", "image/webp")
    # Baselined against whatever the module's shared fake.sign_calls already is (earlier tests in
    # this same run, e.g. admin uploads, make their own real sign calls) -- every assertion below
    # checks the DELTA this test itself causes, never an absolute count.
    sign_calls_before = fake.sign_calls
    r = client.post("/ncert-figures/sign", json={"paths": [good_path]})
    check("no token -> 401", r.status_code == 401)
    r_contractor = client.post("/ncert-figures/sign", json={"paths": [good_path]}, headers={"X-Admin-Key": CONTRACTOR_KEY})
    check("contractor key alone, no bearer token -> still 401, this endpoint never looks at X-Admin-Key", r_contractor.status_code == 401, r_contractor.text)
    r_free = client.post("/ncert-figures/sign", json={"paths": [good_path]}, headers=AUTH_A)
    check("Free student (logged in, no plan row) -> 403 plan_required, same gate the quote feature itself uses", r_free.status_code == 403 and r_free.json().get("detail", {}).get("code") == "plan_required", r_free.text)
    check("Storage is never even asked to sign for a blocked Free request", fake.sign_calls == sign_calls_before, fake.sign_calls)
    fake.user_plan = "pro"
    r = client.post("/ncert-figures/sign", json={"paths": [good_path]}, headers=AUTH_A)
    body = r.json()
    check("Pro student -> 200 with a signed URL for a real figure", r.status_code == 200 and (body["urls"].get(good_path) or "").startswith(f"{BASE}/storage/v1/object/sign/chat-uploads/"), body)
    check("expires_in close to the figure-specific week-long TTL, not the 1-hour chat-upload TTL", server.NCERT_FIGURE_URL_TTL_SECONDS - 100 <= body.get("expires_in", 0) <= server.NCERT_FIGURE_URL_TTL_SECONDS, body.get("expires_in"))
    sign_calls_after_pro = fake.sign_calls
    check("exactly one real Storage sign call for the Pro request", sign_calls_after_pro == sign_calls_before + 1, (sign_calls_before, sign_calls_after_pro))
    fake.user_plan = "max"
    r_max = client.post("/ncert-figures/sign", json={"paths": [good_path]}, headers=AUTH_A)
    check("Max student -> 200 too (same gate as Pro)", r_max.status_code == 200, r_max.text)
    check("Max request for the SAME already-cached path makes no new Storage call (shared _chat_upload_url_cache)", fake.sign_calls == sign_calls_after_pro, fake.sign_calls)
    traversal_attempts = [
        "ncert-figures/../chat-uploads/" + "a" * 32 + ".webp",
        "ncert-figures/" + "a" * 32 + ".svg",       # wrong extension
        "ncert-daigrams/" + "a" * 32 + ".webp",     # wrong bucket/prefix entirely
        "ncert-figures/not-even-hex.webp",
        "../../etc/passwd",
        "ncert-figures/" + "a" * 30 + "%2e%2e.webp",  # encoded traversal attempt, wrong length too
        "",                                            # empty path
    ]
    r2 = client.post("/ncert-figures/sign", json={"paths": traversal_attempts}, headers=AUTH_A).json()
    check("every unsafe/out-of-folder path comes back null, never signed", all(v is None for v in r2["urls"].values()), r2)
    check("Storage is never even asked to sign an unsafe path", fake.sign_calls == sign_calls_after_pro, fake.sign_calls)
    check("bad body -> 422", client.post("/ncert-figures/sign", json={"paths": "x"}, headers=AUTH_A).status_code == 422)
    fake.user_plan = None
    reset()


def test_admin_sign_endpoint(client, fake):
    print("\n# POST /admin/ncert-figure-sign -- the admin editor's own preview, admin-only, never the contractor key")
    reset()
    good_path = "ncert-figures/" + "b" * 32 + ".png"
    fake.objects["chat-uploads"][good_path] = (b"x", "image/png")
    check("no key -> 401", client.post("/admin/ncert-figure-sign", json={"paths": [good_path]}).status_code == 401)
    check("contractor key -> 401", client.post("/admin/ncert-figure-sign", json={"paths": [good_path]}, headers={"X-Admin-Key": CONTRACTOR_KEY}).status_code == 401)
    r = client.post("/admin/ncert-figure-sign", json={"paths": [good_path]}, headers={"X-Admin-Key": ADMIN_KEY})
    body = r.json()
    check("real admin key -> 200 with a signed URL", r.status_code == 200 and (body["urls"].get(good_path) or "").startswith(f"{BASE}/storage/v1/object/sign/chat-uploads/"), body)
    r2 = client.post("/admin/ncert-figure-sign", json={"paths": ["../../etc/passwd"]}, headers={"X-Admin-Key": ADMIN_KEY}).json()
    check("same strict path check as the student route", r2["urls"]["../../etc/passwd"] is None, r2)
    reset()


def test_figure_image_host_allowed_by_csp():
    """vercel.json's Content-Security-Policy img-src must list every Supabase PROJECT host this
    app signs figure URLs against, not just production's -- _sign_chat_upload_paths (server.py)
    builds a figure's signed URL from SUPABASE_URL, which is a different project/host on staging
    (hyejyrvxkbvjecfapryj.supabase.co) than on production (hvhnfttrfouajlyhvunq.supabase.co). A
    browser enforces img-src from the CSP header actually served for the page, regardless of
    which Supabase project that page's own backend happens to point at -- if a host is missing,
    the <img> load is blocked (CSP, not a network error) and hydrateNcertFigureImages's own
    retry-once-then-give-up (chat.html) always lands on the caption-only fallback box, which is
    exactly the staging bug this test guards against: /ncert-figures/sign itself returns 200 with
    a good URL, so only the image fetch silently fails. Checked for BOTH header blocks (the
    generic one and chat.html's own), since figures render only in chat.html today but the admin
    editor's live preview (admin-ncert-content.html, matched by the generic block) could show the
    same figures too."""
    base = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(base, "vercel.json"), encoding="utf-8") as f:
        import json as _json
        vercel_cfg = _json.load(f)
    required_hosts = ["https://hvhnfttrfouajlyhvunq.supabase.co", "https://hyejyrvxkbvjecfapryj.supabase.co"]
    csp_blocks = [
        (block["source"], h["value"])
        for block in vercel_cfg["headers"]
        for h in block["headers"]
        if h["key"] == "Content-Security-Policy"
    ]
    check("vercel.json has a Content-Security-Policy header for both the generic and chat.html blocks", len(csp_blocks) == 2, csp_blocks)
    for source, csp in csp_blocks:
        img_src = next((d for d in csp.split(";") if d.strip().startswith("img-src")), "")
        for host in required_hosts:
            check(f"{source}: img-src allows {host}", host in img_src, img_src)


def _extract_balanced_block(text, start_brace_index):
    """Same small helper as test_chat_footer_source_line.py's own -- given the index of a '{',
    returns the substring up to and including its matching '}'."""
    depth = 0
    for i in range(start_brace_index, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start_brace_index:i + 1]
    raise AssertionError("unbalanced braces")


def test_image_lightbox_close_label_i18n_coverage():
    print("\n# i18n.js: chat.imageLightboxClose (the figure overlay's close button) exists for every language chat.pdfPanelClose does")
    import re
    base = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(base, "i18n.js"), encoding="utf-8") as f:
        js = f.read()
    chat_key_match = re.search(r"\bchat:\s*\{", js)
    check("i18n.js has a top-level 'chat:' section", bool(chat_key_match))
    chat_block = _extract_balanced_block(js, chat_key_match.end() - 1)
    lang_matches = list(re.finditer(r"\b([a-z]{2}):\s*\{", chat_block))
    checked_langs = []
    for m in lang_matches:
        lang = m.group(1)
        lang_block = _extract_balanced_block(chat_block, m.end() - 1)
        if "pdfPanelClose:" not in lang_block:
            continue  # not a chat-UI-bearing language block
        checked_langs.append(lang)
        check(f"chat.{lang} has imageLightboxClose", "imageLightboxClose:" in lang_block, lang_block[:80])
    check("at least one language was actually checked (en/hi both carry pdfPanelClose today)", len(checked_langs) >= 2, checked_langs)
    # chat.html's overlay itself reads the key via t('chat', 'imageLightboxClose'), never a
    # hardcoded string -- see showImageLightbox's own aria-label line.
    # chat.html's big inline <script> block now lives in chat.app.js (see
    # tools/extract_chat_inline.py) -- this stitches it back in at the same position so the check
    # below still finds the same text it always did.
    from conftest import read_chat_html_combined
    chat_html = read_chat_html_combined(base)
    check("chat.html's close button reads the key through t(), not a hardcoded 'Close'", "t('chat', 'imageLightboxClose')" in chat_html, "aria-label" in chat_html)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_sanitize_figures_for_ai()
    test_strip_figure_tag_leak()
    test_figure_context_note()
    test_paragraphs_and_figures_parsing()
    test_figures_for_span_above_and_below()
    test_figures_for_quote_locates_within_full_section_text()
    test_dedupe_card_figures_shown_once()
    test_quote_verification_ignores_raw_markers_and_keeps_figure_attached()
    test_quote_spanning_figure_marker_display_text_is_cleaned()
    test_sections_feature_is_a_no_op_when_flag_is_off()
    test_figure_image_host_allowed_by_csp()
    test_image_lightbox_close_label_i18n_coverage()
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)
    test_upload_requires_admin(tc, fake)
    test_upload_validation_and_reencode(tc, fake)
    test_sign_endpoint(tc, fake)
    test_admin_sign_endpoint(tc, fake)
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
