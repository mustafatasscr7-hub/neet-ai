"""Unit tests for server.py's _resize_diagram_image_sync (/admin/diagram-upload and
/admin/pyq-diagram-upload's shared downscale/re-encode step).

Added after a production investigation into slow diagram loads in the mobile PYQ bank: live
sampling of the Q-Daigrams-BIO bucket found admin uploads landing as raw, full-resolution
screenshots (one as large as 2304x1348px / 1.67MB) for a card that only ever displays them at
roughly 350x160 logical px -- the dominant cost behind the multi-second loads, well ahead of any
caching or URL-resolution gap (the mobile app already uses expo-image with cachePolicy
"memory-disk", and /pyq-browse already returns diagram_url inline with no extra round trip).

All images here are synthetic (generated with Pillow), not real diagram content, so this suite
has no network or fixture-file dependency.

Run with: python test_diagram_resize.py
Plain pass/fail harness like test_ncert_normalize.py.
"""
import io
import sys

import server
from PIL import Image

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


def _make_png(size, mode="RGB"):
    # A gradient, not a flat fill -- a flat-color PNG compresses to near-nothing regardless of
    # resize, which would hide a real regression in the resize step itself.
    img = Image.new(mode, size)
    px = img.load()
    w, h = size
    for y in range(h):
        for x in range(0, w, max(1, w // 64) if w >= 64 else 1):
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


def test_oversized_png_is_downscaled_and_shrunk():
    original = _make_png((2304, 1348))
    result = server._resize_diagram_image_sync(original, "png")
    out_img = Image.open(io.BytesIO(result))
    check(
        "oversized PNG is downscaled to within DIAGRAM_MAX_DIMENSION",
        max(out_img.size) <= server.DIAGRAM_MAX_DIMENSION,
        f"got {out_img.size}",
    )
    check(
        "downscaled PNG keeps aspect ratio",
        abs(out_img.size[0] / out_img.size[1] - 2304 / 1348) < 0.01,
        f"got {out_img.size}",
    )
    check(
        "downscaled PNG is smaller than the original",
        len(result) < len(original),
        f"{len(original)} -> {len(result)}",
    )


def test_small_png_dimensions_are_untouched():
    original = _make_png((200, 100))
    result = server._resize_diagram_image_sync(original, "png")
    out_img = Image.open(io.BytesIO(result))
    check("small PNG's dimensions are unchanged", out_img.size == (200, 100), f"got {out_img.size}")
    check(
        "re-encode of an already-small PNG never grows it",
        len(result) <= len(original),
        f"{len(original)} -> {len(result)}",
    )


def test_oversized_jpeg_is_downscaled_and_stays_jpeg():
    original = _make_jpeg((2000, 2000))
    result = server._resize_diagram_image_sync(original, "jpg")
    out_img = Image.open(io.BytesIO(result))
    check("oversized JPEG is downscaled", max(out_img.size) <= server.DIAGRAM_MAX_DIMENSION, f"got {out_img.size}")
    check("downscaled JPEG re-encodes as JPEG, not some other format", out_img.format == "JPEG", f"got {out_img.format}")
    check("downscaled JPEG is smaller than the original", len(result) < len(original), f"{len(original)} -> {len(result)}")


def test_svg_extension_is_never_touched():
    # Not real SVG markup -- the point is the ext=="svg" short-circuit fires before Pillow ever
    # sees the bytes, so garbage here must still come back byte-identical.
    original = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"
    result = server._resize_diagram_image_sync(original, "svg")
    check("SVG bytes pass through byte-identical", result == original)


def test_corrupt_image_bytes_pass_through_unchanged():
    original = b"this is not a real image file, just plain bytes"
    result = server._resize_diagram_image_sync(original, "png")
    check("undecodable bytes pass through unchanged rather than raising", result == original)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_oversized_png_is_downscaled_and_shrunk()
    test_small_png_dimensions_are_untouched()
    test_oversized_jpeg_is_downscaled_and_stays_jpeg()
    test_svg_extension_is_never_touched()
    test_corrupt_image_bytes_pass_through_unchanged()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
