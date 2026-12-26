"""One-time backfill: lossless recompression + Cache-Control fix for every Q-Daigrams-BIO
diagram, replacing the earlier resize-based approach (reverted -- see
restore_diagrams_from_backup.py). Diagrams have a zoom view where legibility matters, so this
NEVER changes pixel dimensions or discards any pixel data -- only how the same pixels are
encoded, plus a Cache-Control header real uploads never set.

For each object, three byte-for-byte-equivalent encodings of the SAME pixels are compared:
    - the original bytes, unchanged
    - the same pixels re-saved as PNG with Pillow's own best lossless settings
    - the same pixels saved as lossless WebP (quality=100, lossless=True, method=6)
and whichever is smallest is kept -- never anything larger than the original, and never
anything that doesn't decode back to pixel-identical data (checked with PIL.ImageChops, not
assumed from the "lossless" flag alone). A WebP result keeps the object's existing filename/key
(still ending .png/.jpg) with Content-Type set to image/webp -- nothing in this codebase decides
how to render a diagram_url by its extension, only by the bytes/Content-Type a browser or
expo-image actually receives (confirmed by grepping every diagram_url consumer, web and mobile,
before this script was written).

Also sets Cache-Control: public, max-age=31536000, immutable on every object touched -- these
were previously served as "private, no-cache" (confirmed live: Cloudflare's own CF-Cache-Status
was DYNAMIC on every request, i.e. never cached at the edge; a direct test with this header set
flipped it to HIT on the very next request, see the same test's report).

A separate backup of the TRUE original already exists at _backfill_originals_20261224/ for the
1014 objects the earlier (reverted) resize pass touched, restored there before this ever ran --
this script does not create a second backup; those are the safety net for everything it touches.

    python recompress_diagrams_backfill.py               # dry run: reports real before/after
                                                           # sizes, writes/overwrites nothing
    python recompress_diagrams_backfill.py --apply        # overwrites + verifies every object

Safe to re-run: an object already at (or smaller than) its best lossless encoding is reported as
"already optimal" and left untouched.
"""
import argparse
import hashlib
import io
import json
import sys

import httpx
import server
from PIL import Image, ImageChops

URL = server.SUPABASE_URL
BUCKET = "Q-Daigrams-BIO"
HEADERS = {"apikey": server.SUPABASE_SERVICE_KEY, "Authorization": f"Bearer {server.SUPABASE_SERVICE_KEY}"}
CACHE_CONTROL = "public, max-age=31536000, immutable"
HTTP_TIMEOUT = httpx.Timeout(connect=10, read=180, write=180, pool=10)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def list_objects(client: httpx.Client, prefix: str = "") -> dict:
    out, folders = {}, [prefix]
    while folders:
        folder = folders.pop()
        offset = 0
        while True:
            resp = client.post(
                f"{URL}/storage/v1/object/list/{BUCKET}", headers=HEADERS,
                json={"prefix": folder, "limit": 1000, "offset": offset}, timeout=HTTP_TIMEOUT,
            )
            resp.raise_for_status()
            items = resp.json()
            for item in items:
                key = f"{folder}/{item['name']}" if folder else item["name"]
                if key.startswith("_"):
                    continue
                if item.get("id"):
                    out[key] = (item.get("metadata") or {}).get("size")
                else:
                    folders.append(key)
            if len(items) < 1000:
                break
            offset += 1000
    return out


def fetch(client: httpx.Client, key: str) -> tuple:
    resp = client.get(f"{URL}/storage/v1/object/{BUCKET}/{key}", headers=HEADERS, timeout=HTTP_TIMEOUT)
    resp.raise_for_status()
    return resp.content, resp.headers.get("content-type", "application/octet-stream"), resp.headers.get("cache-control", "")


def put(client: httpx.Client, key: str, data: bytes, content_type: str) -> None:
    resp = client.put(
        f"{URL}/storage/v1/object/{BUCKET}/{key}",
        headers={**HEADERS, "Content-Type": content_type, "cache-control": CACHE_CONTROL},
        content=data, timeout=HTTP_TIMEOUT,
    )
    resp.raise_for_status()


def ext_of(key: str) -> str:
    return key.rsplit(".", 1)[-1].lower() if "." in key else ""


def images_pixel_identical(img_a: Image.Image, img_b: Image.Image) -> bool:
    if img_a.size != img_b.size:
        return False
    a, b = img_a.convert("RGBA"), img_b.convert("RGBA")
    return ImageChops.difference(a, b).getbbox() is None


def best_lossless_encoding(original: bytes, ext: str) -> tuple:
    """Returns (bytes, content_type) -- the smallest of {original, png_optimized, webp_lossless}
    that is strictly smaller than `original` AND verified pixel-identical to it. Falls back to
    (original, None) untouched if nothing qualifies (SVG, undecodable, or nothing smaller)."""
    if ext == "svg":
        return original, None
    try:
        img = Image.open(io.BytesIO(original))
        img.load()
    except Exception:
        return original, None

    candidates = []  # (size, bytes, content_type)
    try:
        out = io.BytesIO()
        img.save(out, format="PNG", optimize=True, compress_level=9)
        data = out.getvalue()
        if len(data) < len(original):
            check = Image.open(io.BytesIO(data))
            if images_pixel_identical(img, check):
                candidates.append((len(data), data, "image/png"))
    except Exception:
        pass
    try:
        out = io.BytesIO()
        img.save(out, format="WEBP", lossless=True, quality=100, method=6)
        data = out.getvalue()
        if len(data) < len(original):
            check = Image.open(io.BytesIO(data))
            if images_pixel_identical(img, check):
                candidates.append((len(data), data, "image/webp"))
    except Exception:
        pass

    if not candidates:
        return original, None
    candidates.sort(key=lambda c: c[0])
    _, data, content_type = candidates[0]
    return data, content_type


def plan_one(client: httpx.Client, key: str):
    original, content_type, cache_control = fetch(client, key)
    best_bytes, best_content_type = best_lossless_encoding(original, ext_of(key))
    return original, content_type, cache_control, best_bytes, (best_content_type or content_type)


def apply_one(client: httpx.Client, key: str, best_bytes: bytes, best_content_type: str) -> dict:
    entry = {"key": key, "new_size": len(best_bytes), "new_content_type": best_content_type,
              "new_sha256": sha256(best_bytes)}
    try:
        put(client, key, best_bytes, best_content_type)
        entry["status"] = "APPLIED"
    except Exception as e:
        entry["status"] = "EXCEPTION"
        entry["error"] = str(e)
    return entry


def verify_applied(client: httpx.Client, manifest: list) -> None:
    applied = [e for e in manifest if e["status"] == "APPLIED"]
    for i, entry in enumerate(applied, 1):
        try:
            live, live_ct, _ = fetch(client, entry["key"])
            if sha256(live) == entry["new_sha256"]:
                entry["status"] = "OK"
            else:
                entry["status"] = "MISMATCH"
        except Exception as e:
            entry["status"] = "VERIFY_EXCEPTION"
            entry["error"] = str(e)
        if i % 100 == 0:
            print(f"  verified {i}/{len(applied)}...", flush=True)


def main():
    import os

    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        objects = list_objects(client)
        print(f"Objects in {BUCKET}/: {len(objects)}")

        total_original = 0
        total_best = 0
        would_improve = []       # bytes shrink -- needs a real re-encode upload
        cache_control_only = []  # bytes already optimal, but Cache-Control still needs fixing
        already_optimal = []     # bytes optimal AND Cache-Control already correct -- untouched
        errors = []

        for i, key in enumerate(sorted(objects), 1):
            try:
                original, orig_ct, cache_control, best_bytes, best_ct = plan_one(client, key)
            except Exception as e:
                errors.append((key, str(e)))
                print(f"  [{i}/{len(objects)}] ERROR reading {key}: {e}")
                continue
            total_original += len(original)
            if len(best_bytes) < len(original):
                total_best += len(best_bytes)
                would_improve.append((key, best_bytes, best_ct))
                print(f"  [{i}/{len(objects)}] {key}: {len(original)} -> {len(best_bytes)} bytes "
                      f"({100 * len(best_bytes) / len(original):.1f}%, {best_ct})")
            else:
                total_best += len(original)
                if cache_control != CACHE_CONTROL:
                    cache_control_only.append((key, original, orig_ct))
                    print(f"  [{i}/{len(objects)}] {key}: already optimal size, re-uploading "
                          f"unchanged only to fix Cache-Control (was '{cache_control}')")
                else:
                    already_optimal.append(key)

        print("\n--- PLAN ---")
        print(f"Total objects: {len(objects)}")
        print(f"Already optimal (size AND Cache-Control correct, fully untouched): {len(already_optimal)}")
        print(f"Cache-Control fix only (same bytes, re-uploaded just for the header): {len(cache_control_only)}")
        print(f"Would shrink (lossless re-encode + Cache-Control fix): {len(would_improve)}")
        print(f"Read errors: {len(errors)}")
        print(f"Total bytes now: {total_original:,}")
        print(f"Total bytes after lossless re-encode: {total_best:,}")
        if total_original:
            saved = total_original - total_best
            print(f"Bytes saved: {saved:,} ({100 * saved / total_original:.1f}%)")
        print(f"\nCache-Control will be set to '{CACHE_CONTROL}' on every object re-uploaded above "
              f"({len(would_improve) + len(cache_control_only)} of them total) when run with --apply.")
        if errors:
            print("\nObjects that failed to read (left untouched):")
            for key, err in errors:
                print(f"  {key}: {err}")

        to_apply = [(key, best_bytes, best_ct) for key, best_bytes, best_ct in would_improve] + \
                   [(key, original, orig_ct) for key, original, orig_ct in cache_control_only]

        if not args.apply:
            print("\nDry run only -- nothing uploaded. Re-run with --apply to backfill.")
            return

        if not to_apply:
            print("\nNothing to apply.")
            return

        os.makedirs("backups", exist_ok=True)
        manifest = []
        with open("backups/diagram_recompress_backfill.jsonl", "w", encoding="utf-8") as mf:
            for i, (key, best_bytes, best_ct) in enumerate(to_apply, 1):
                entry = apply_one(client, key, best_bytes, best_ct)
                manifest.append(entry)
                mf.write(json.dumps(entry) + "\n")
                mf.flush()
                print(f"  [{i}/{len(to_apply)}] {key}: {entry['status']}")

        print("\nRunning the deferred verification pass...")
        verify_applied(client, manifest)
        with open("backups/diagram_recompress_backfill.jsonl", "w", encoding="utf-8") as mf:
            for entry in manifest:
                mf.write(json.dumps(entry) + "\n")

        ok = [e for e in manifest if e["status"] == "OK"]
        bad = [e for e in manifest if e["status"] != "OK"]
        print(f"\nFinal: {len(ok)}/{len(manifest)} verified OK.")
        if bad:
            print(f"NOT verified -- needs a manual look ({len(bad)}):")
            for e in bad:
                print(f"  {e['key']}: {e['status']}" + (f" ({e['error']})" if e.get("error") else ""))
        print("Manifest written to backups/diagram_recompress_backfill.jsonl")
        if bad:
            sys.exit(1)


if __name__ == "__main__":
    main()
