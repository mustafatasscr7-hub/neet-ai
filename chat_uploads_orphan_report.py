"""Read-only audit: how many objects in the private chat-uploads bucket (server.CHAT_UPLOADS_
BUCKET) are no longer referenced by any chat of their owner -- the retention-sweep/account-delete/
chat-delete paths cover the normal cases, but a gap (a crash mid-cleanup, an old row from before
POST /chats/delete deleted its own uploads) can still leave orphans behind.

Prints ONLY the object count, orphan count and total orphan bytes -- never a file path, user id,
or anything else that could identify a student. Deletes nothing; this is for deciding whether a
one-time cleanup is worth doing and how big it would be.

Uses the Supabase service key directly, same as migrate_chat_uploads_private.py -- no running
server or X-Admin-Key header involved, so whoever can run this already holds full admin access.

Run: python chat_uploads_orphan_report.py
"""
import json

import httpx
import server

URL = server.SUPABASE_URL
HEADERS = {"apikey": server.SUPABASE_SERVICE_KEY, "Authorization": f"Bearer {server.SUPABASE_SERVICE_KEY}"}
BUCKET = server.CHAT_UPLOADS_BUCKET


def list_objects(client):
    """{key: size} for every object in the bucket, recursive -- same approach as
    migrate_chat_uploads_private.py's own list_objects."""
    out, folders = {}, [""]
    while folders:
        folder = folders.pop()
        offset = 0
        while True:
            resp = client.post(f"{URL}/storage/v1/object/list/{BUCKET}", headers=HEADERS,
                               json={"prefix": folder, "limit": 1000, "offset": offset})
            resp.raise_for_status()
            items = resp.json()
            for item in items:
                key = f"{folder}/{item['name']}" if folder else item["name"]
                if item.get("id"):
                    out[key] = (item.get("metadata") or {}).get("size") or 0
                else:
                    folders.append(key)
            if len(items) < 1000:
                break
            offset += 1000
    return out


def referenced_paths(client):
    """Every bucket key any chat still points to, scoped to that chat's OWN user_id -- the exact
    same owner check server._chat_upload_path enforces live, so this matches what
    server._cleanup_deleted_chat_uploads would keep rather than delete."""
    refs, offset = set(), 0
    while True:
        resp = client.get(f"{URL}/rest/v1/chats", headers=HEADERS,
                          params={"select": "user_id,messages", "order": "id.asc", "limit": 100, "offset": offset})
        resp.raise_for_status()
        rows = resp.json()
        for row in rows:
            user_id = row.get("user_id")
            if not user_id:
                continue
            for m in server._CHAT_UPLOAD_REF_RE.finditer(json.dumps(row.get("messages"))):
                path = server._chat_upload_path(m.group(0), user_id)
                if path:
                    refs.add(path)
        if len(rows) < 100:
            return refs
        offset += 100


def main():
    with httpx.Client(timeout=60) as client:
        objects = list_objects(client)
        referenced = referenced_paths(client)
        orphan_bytes = [size for key, size in objects.items() if key not in referenced]
        print(f"chat-uploads objects: {len(objects)}")
        print(f"orphan count: {len(orphan_bytes)}")
        print(f"orphan bytes: {sum(orphan_bytes)}")


if __name__ == "__main__":
    main()
