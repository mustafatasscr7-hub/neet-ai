"""Restores the Q-Daigrams-BIO objects that the (now-abandoned) resize backfill already
overwrote, copying each one's verified backup (under _backfill_originals_20261224/) back over
the live, resized version at its original key. Backups are left in place afterward -- they are
not deleted by this script.

For each key: fetches the backup fresh, uploads it over the live key, then re-fetches the live
object and sha256-compares it to the backup -- a restore is only counted done once that
comparison has actually happened and matched, the same "verify, don't assume" standard the
backfill itself was built to.

    python restore_diagrams_from_backup.py              # dry run: compares current live bytes
                                                          # against backup, reports what differs
    python restore_diagrams_from_backup.py --apply      # restores + verifies every key
"""
import argparse
import hashlib
import json
import sys

import httpx
import server

URL = server.SUPABASE_URL
BUCKET = "Q-Daigrams-BIO"
BACKUP_PREFIX = "_backfill_originals_20261224"
HEADERS = {"apikey": server.SUPABASE_SERVICE_KEY, "Authorization": f"Bearer {server.SUPABASE_SERVICE_KEY}"}
HTTP_TIMEOUT = httpx.Timeout(connect=10, read=180, write=180, pool=10)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def list_keys(client: httpx.Client, prefix: str) -> list:
    out, offset = [], 0
    while True:
        resp = client.post(
            f"{URL}/storage/v1/object/list/{BUCKET}", headers=HEADERS,
            json={"prefix": prefix, "limit": 1000, "offset": offset}, timeout=HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        items = resp.json()
        out.extend(it["name"] for it in items if it.get("id"))
        if len(items) < 1000:
            return out
        offset += 1000


def fetch(client: httpx.Client, key: str) -> tuple:
    resp = client.get(f"{URL}/storage/v1/object/{BUCKET}/{key}", headers=HEADERS, timeout=HTTP_TIMEOUT)
    resp.raise_for_status()
    return resp.content, resp.headers.get("content-type", "application/octet-stream")


def put(client: httpx.Client, key: str, data: bytes, content_type: str) -> None:
    resp = client.put(
        f"{URL}/storage/v1/object/{BUCKET}/{key}", headers={**HEADERS, "Content-Type": content_type},
        content=data, timeout=HTTP_TIMEOUT,
    )
    resp.raise_for_status()


def restore_one(client: httpx.Client, key: str) -> dict:
    entry = {"key": key}
    try:
        backup, content_type = fetch(client, f"{BACKUP_PREFIX}/{key}")
        entry["backup_sha256"] = sha256(backup)
        entry["backup_size"] = len(backup)
        put(client, key, backup, content_type)
        entry["status"] = "RESTORED"
        return entry
    except Exception as e:
        entry["status"] = "EXCEPTION"
        entry["error"] = str(e)
        return entry


def verify_restored(client: httpx.Client, manifest: list) -> None:
    """Separate final pass, same reasoning as the backfill script's own verify_applied: an
    immediate re-read of a long-served key is unreliable right after overwriting it, so this
    checks everything again afterward instead of blocking each restore on its own re-read."""
    restored = [e for e in manifest if e["status"] == "RESTORED"]
    for i, entry in enumerate(restored, 1):
        try:
            live, _ = fetch(client, entry["key"])
            entry["status"] = "OK" if sha256(live) == entry["backup_sha256"] else "MISMATCH"
        except Exception as e:
            entry["status"] = "VERIFY_EXCEPTION"
            entry["error"] = str(e)
        if i % 100 == 0:
            print(f"  verified {i}/{len(restored)}...", flush=True)


def main():
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        keys = sorted(list_keys(client, BACKUP_PREFIX))
        print(f"Backed-up keys to restore: {len(keys)}")

        if not args.apply:
            # Dry run: just confirm the backup is still readable and show how it currently
            # differs from the live (resized) object, without changing anything.
            differs = 0
            for i, key in enumerate(keys, 1):
                try:
                    backup, _ = fetch(client, f"{BACKUP_PREFIX}/{key}")
                    live, _ = fetch(client, key)
                except Exception as e:
                    print(f"  [{i}/{len(keys)}] ERROR {key}: {e}")
                    continue
                if sha256(backup) != sha256(live):
                    differs += 1
                print(f"  [{i}/{len(keys)}] {key}: backup={len(backup)} live={len(live)}")
            print(f"\n{differs}/{len(keys)} currently differ from their backup (expected: all of them, "
                  f"since they were resized). Re-run with --apply to restore.")
            return

        manifest = []
        with open("backups/diagram_restore_manifest.jsonl", "w", encoding="utf-8") as mf:
            for i, key in enumerate(keys, 1):
                entry = restore_one(client, key)
                manifest.append(entry)
                mf.write(json.dumps(entry) + "\n")
                mf.flush()
                print(f"  [{i}/{len(keys)}] {key}: {entry['status']}")

        print("\nRunning the deferred restore-verification pass...")
        verify_restored(client, manifest)
        with open("backups/diagram_restore_manifest.jsonl", "w", encoding="utf-8") as mf:
            for entry in manifest:
                mf.write(json.dumps(entry) + "\n")

        ok = [e for e in manifest if e["status"] == "OK"]
        bad = [e for e in manifest if e["status"] != "OK"]
        print(f"\nFinal: {len(ok)}/{len(manifest)} restored and verified identical to their backup.")
        if bad:
            print(f"NOT verified -- needs a manual look ({len(bad)}):")
            for e in bad:
                print(f"  {e['key']}: {e['status']}" + (f" ({e['error']})" if e.get("error") else ""))
            sys.exit(1)


if __name__ == "__main__":
    main()
