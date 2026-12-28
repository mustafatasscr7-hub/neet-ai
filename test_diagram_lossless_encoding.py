"""Unit tests for server.py's _best_lossless_diagram_encoding (/admin/diagram-upload and
/admin/pyq-diagram-upload's shared re-encode step).

Replaces test_diagram_resize.py: an earlier version of this fix downscaled oversized diagrams
(DIAGRAM_MAX_DIMENSION) to cut mobile PYQ-bank load times, shipped, then was reverted the same
day -- diagrams have a zoom view where legibility matters, and resizing to a display-sized
resolution degrades that. This version never changes pixel dimensions; it only tries cheaper
lossless encodings of the exact same pixels (re-optimized PNG, lossless WebP) and keeps whichever
is smallest and verified pixel-identical, so the dominant assertion in every test below is that
dimensions are UNCHANGED -- that's the specific regression this file exists to catch.

All images here are synthetic (generated with Pillow), not real diagram content, so this suite
has no network or fixture-file dependency.

Run with: python test_diagram_lossless_encoding.py
Plain pass/fail harness like test_ncert_normalize.py.
"""
import io
import sys

import server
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
        print(f"  FAIL: {label}  {detail}")


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    """Same pytest-visibility gap as test_answer_quality_fixes.py/test_no_service_key_bearer.py --
    without this, pytest reports every test_* function here as PASSED regardless of what
    check() recorded, since none of them use a bare assert."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


def _make_gradient_png(size, mode="RGBA"):
    # A gradient, not a flat fill -- a flat-color PNG already compresses to almost nothing, which
    # would hide a real regression in the re-encode step (nothing left to improve on).
    img = Image.new(mode, size)
    px = img.load()
    w, h = size
    for y in range(h):
        for x in range(w):
            color = ((x * 255) // max(w, 1), (y * 255) // max(h, 1), 128)
            px[x, y] = color if mode == "RGB" else color + (255,)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _make_jpeg(size):
    img = Image.new("RGB", size, (200, 120, 60))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=95)
    return out.getvalue()


def _decoded_pixels_equal(bytes_a, bytes_b):
    a = Image.open(io.BytesIO(bytes_a)).convert("RGBA")
    b = Image.open(io.BytesIO(bytes_b)).convert("RGBA")
    if a.size != b.size:
        return False
    from PIL import ImageChops
    return ImageChops.difference(a, b).getbbox() is None


def test_large_gradient_png_shrinks_without_changing_dimensions():
    original = _make_gradient_png((1600, 1200))
    result, content_type = server._best_lossless_diagram_encoding(original, "png")
    out_img = Image.open(io.BytesIO(result))
    check(
        "dimensions are UNCHANGED -- this is the regression the resize-based version caused",
        out_img.size == (1600, 1200),
        f"got {out_img.size}",
    )
    check("result is smaller than the original", len(result) < len(original), f"{len(original)} -> {len(result)}")
    check("result is pixel-identical to the original", _decoded_pixels_equal(original, result))
    check("content_type reflects the chosen encoding (png or webp)", content_type in ("image/png", "image/webp"), content_type)


def test_already_minimal_png_is_left_alone():
    # A single flat pixel, upscaled with nearest-neighbor -- genuinely nothing left to compress.
    tiny = Image.new("RGBA", (4, 4), (10, 20, 30, 255))
    out = io.BytesIO()
    tiny.save(out, format="PNG", optimize=True, compress_level=9)
    original = out.getvalue()
    result, content_type = server._best_lossless_diagram_encoding(original, "png")
    out_img = Image.open(io.BytesIO(result))
    check("dimensions are unchanged", out_img.size == (4, 4), f"got {out_img.size}")
    check("result is never larger than the original", len(result) <= len(original), f"{len(original)} -> {len(result)}")
    check("result is pixel-identical to the original", _decoded_pixels_equal(original, result))


def test_jpeg_input_keeps_dimensions_and_pixels():
    original = _make_jpeg((1200, 900))
    result, content_type = server._best_lossless_diagram_encoding(original, "jpg")
    out_img = Image.open(io.BytesIO(result))
    check("JPEG input keeps its original dimensions", out_img.size == (1200, 900), f"got {out_img.size}")
    check(
        "result's decoded pixels match the original JPEG's decoded pixels exactly "
        "(no additional generational loss beyond what the JPEG already had)",
        _decoded_pixels_equal(original, result),
    )


def test_svg_extension_is_never_touched():
    # Not real SVG markup -- the point is the ext=="svg" short-circuit fires before Pillow ever
    # sees the bytes, so garbage here must still come back byte-identical.
    original = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"
    result, content_type = server._best_lossless_diagram_encoding(original, "svg")
    check("SVG bytes pass through byte-identical", result == original)
    check("SVG content_type is None (caller keeps its own)", content_type is None)


def test_corrupt_image_bytes_pass_through_unchanged():
    original = b"this is not a real image file, just plain bytes"
    result, content_type = server._best_lossless_diagram_encoding(original, "png")
    check("undecodable bytes pass through unchanged rather than raising", result == original)
    check("undecodable bytes get content_type None", content_type is None)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_large_gradient_png_shrinks_without_changing_dimensions()
    test_already_minimal_png_is_left_alone()
    test_jpeg_input_keeps_dimensions_and_pixels()
    test_svg_extension_is_never_touched()
    test_corrupt_image_bytes_pass_through_unchanged()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
