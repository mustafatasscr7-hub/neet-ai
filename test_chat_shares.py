"""Public chat sharing (snapshot links): /shares, /shares/{id}/update, /shares/{id} (DELETE),
GET /shares (list), GET /public/shares/{id}. Offline-mock shape like test_chats_sync.py --
Supabase is an httpx.MockTransport, nothing here ever reaches the real Supabase project.

Checks:
1. Create: snapshot excludes attachment/diagram/NCERT-quote data except a PDF's own filename
   (hasPdf/pdfName, never the storage reference), keeps role/text/time, text unaltered verbatim,
   chat ownership enforced (other user's chat -> 404).
2. Create is idempotent: a chat that already has an active share returns that same share, no
   second insert.
3. Caps: >300 messages and a snapshot over 500 KB are both rejected (400), no row written.
4. The 50-active-shares-per-user ceiling is enforced (400) and does not count revoked shares.
5. Update replaces the snapshot and keeps the same id; owner-only.
6. Unshare (DELETE) revokes, and the public link then 404s; an unknown id gives the SAME 404.
7. Public response carries ONLY title/messages/created_at/updated_at for a logged-out or
   non-owner request -- no user_id/chat_id/view_count/email -- and sets Cache-Control: no-store.
8. Public GET increments view_count.
9. POST /shares has its own real rate-limit spec (10/hour, by account).
10. GET /public/shares/{id} takes an OPTIONAL bearer token: the verified owner's own request
    (and only that request) also gets is_owner=true and chat_id; a non-owner, a logged-out
    request, and an invalid/garbage token all get neither field.
11. The read-only view now lives inside chat.html itself (/share/:id rewrites to chat.html, not
    a separate share.html), with root-absolute asset paths and its own noindex injected at
    runtime rather than baked into the static <head> (static-file checks, no server needed).
12. A 'people' share: a verified but non-invited viewer gets 403 no_access; a logged-out or
    unverifiable-token viewer gets 401 login_required, so chat.html can tell "sign in" and "you
    need access" apart.

Run with: python test_chat_shares.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import httpx
import pytest
import server
from conftest import assert_no_new_check_failures
from fastapi.testclient import TestClient

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


UID_A = "aaaaaaaa-0000-4000-8000-00000000000a"
UID_B = "bbbbbbbb-0000-4000-8000-00000000000b"
UID_C = "cccccccc-0000-4000-8000-00000000000c"
TOKENS = {"token-a": UID_A, "token-b": UID_B, "token-c": UID_C}
EMAILS = {UID_A: "owner@example.com", UID_B: "other@example.com", UID_C: "invitee@example.com"}
CHAT_1 = "11111111-1111-4111-8111-111111111111"
CHAT_2 = "22222222-2222-4222-8222-222222222222"
CHAT_B = "33333333-3333-4333-8333-333333333333"


def auth(token):
    return {"Authorization": f"Bearer {token}", "X-Real-IP": "203.0.113.50"}


def make_messages(n=3):
    """Messages shaped like real currentConversation entries -- every field a live message
    object can carry BESIDES role/text/time, so the snapshot builder has something real to strip."""
    msgs = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "ai"
        m = {"role": role, "text": f"message {i} $E=mc^2$", "time": f"2026-12-0{(i % 9) + 1}T10:00:00+00:00"}
        if role == "user":
            m["images"] = ["https://example.com/private-upload.png"]
            m["pdf"] = "https://example.com/private.pdf"
            m["pdfName"] = "notes.pdf"
        else:
            m["diagram"] = {"url": "https://example.com/diagram.png"}
            m["ncertQuotes"] = [{"quote": "a verified NCERT sentence", "citation": "NCERT Ch 1"}]
            m["versions"] = [{"text": "old version"}]
            m["activeVersionIndex"] = 0
            m["plannerCard"] = {"title": "Revise", "due": "2026-12-20", "status": "pending"}
        msgs.append(m)
    return msgs


class FakeSupabase:
    def __init__(self):
        self.chats = {}
        self.shares = {}
        self.invites = []  # list of {share_id, email, created_at} -- no real id needed for tests
        self.insert_calls = 0
        self.view_rpc_calls = 0
        self.force_insert_conflict = None  # {"kind": "chat_pair", "winner": {...}} or {"kind": "id_pkey"}

    def seed_chat(self, chat_id, user_id, title, messages):
        self.chats[chat_id] = {"id": chat_id, "user_id": user_id, "title": title, "messages": messages}

    @staticmethod
    def _match(row, params):
        for k, v in params.items():
            if k in ("select", "order", "limit", "offset"):
                continue
            if v == "is.null":
                if row.get(k) is not None:
                    return False
            elif isinstance(v, str) and v.startswith("eq."):
                if str(row.get(k)) != v[3:]:
                    return False
            elif isinstance(v, str) and v.startswith("in.(") and v.endswith(")"):
                allowed = v[4:-1].split(",")
                if str(row.get(k)) not in allowed:
                    return False
        return True

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        params = dict(request.url.params)

        if path == "/auth/v1/user":
            authz = request.headers.get("authorization", "")
            uid = TOKENS.get(authz[7:]) if authz.lower().startswith("bearer ") else None
            return httpx.Response(200, json={"id": uid, "email": EMAILS.get(uid)}) if uid else httpx.Response(401, json={})

        if path == "/rest/v1/chats" and method == "GET":
            return httpx.Response(200, json=[c for c in self.chats.values() if self._match(c, params)])

        if path == "/rest/v1/chats" and method == "DELETE":
            matches = [c for c in self.chats.values() if self._match(c, params)]
            for c in matches:
                del self.chats[c["id"]]
            return httpx.Response(200, json=matches, headers={"content-range": f"0-0/{len(matches)}"})

        if path == "/rest/v1/chat_shares":
            if method == "GET":
                matches = [s for s in self.shares.values() if self._match(s, params)]
                headers = {}
                if "count=exact" in request.headers.get("prefer", ""):
                    headers["content-range"] = f"0-0/{len(matches)}"
                return httpx.Response(200, json=matches, headers=headers)
            if method == "POST":
                if self.force_insert_conflict:
                    conflict = self.force_insert_conflict
                    self.force_insert_conflict = None
                    if conflict["kind"] == "chat_pair":
                        # Simulates another request's insert committing concurrently, right
                        # between this request's own early SELECT (which found nothing) and its
                        # INSERT -- the future partial unique index would report this as 23505
                        # naming chat_id/user_id, never id.
                        winner = conflict["winner"]
                        self.shares[winner["id"]] = dict(winner)
                        return httpx.Response(409, json={
                            "code": "23505",
                            "details": f"Key (chat_id, user_id)=({winner['chat_id']}, {winner['user_id']}) already exists.",
                            "message": "duplicate key value violates unique constraint \"chat_shares_active_chat_user_key\"",
                        })
                    return httpx.Response(409, json={
                        "code": "23505",
                        "details": "Key (id)=(some-other-share-id) already exists.",
                        "message": "duplicate key value violates unique constraint \"chat_shares_pkey\"",
                    })
                body = json.loads(request.content)
                self.shares[body["id"]] = dict(body)
                self.insert_calls += 1
                return httpx.Response(201, json=[body])
            if method == "PATCH":
                body = json.loads(request.content)
                matches = [s for s in self.shares.values() if self._match(s, params)]
                for s in matches:
                    s.update(body)
                return httpx.Response(200, json=matches, headers={"content-range": f"0-0/{len(matches)}"})

        if path == "/rest/v1/chat_share_invites":
            if method == "GET":
                matches = [i for i in self.invites if self._match(i, params)]
                headers = {}
                if "count=exact" in request.headers.get("prefer", ""):
                    headers["content-range"] = f"0-0/{len(matches)}"
                return httpx.Response(200, json=matches, headers=headers)
            if method == "POST":
                body = json.loads(request.content)
                row = {"share_id": body["share_id"], "email": body["email"], "created_at": "2026-12-18T00:00:00+00:00"}
                self.invites.append(row)
                return httpx.Response(201, json=[row])
            if method == "DELETE":
                matches = [i for i in self.invites if self._match(i, params)]
                self.invites = [i for i in self.invites if i not in matches]
                return httpx.Response(200, json=matches)

        if path == "/rest/v1/rpc/increment_share_view_count" and method == "POST":
            body = json.loads(request.content)
            sid = body.get("p_share_id")
            if sid in self.shares:
                self.shares[sid]["view_count"] = (self.shares[sid].get("view_count") or 0) + 1
            self.view_rpc_calls += 1
            return httpx.Response(200, json=None)

        # ---- Minimal support for /account/delete's OWN flow (test_account_delete_revokes_
        # shares below) -- this test cares only about chat_shares getting revoked as part of
        # that endpoint, not about faithfully modeling every other table/bucket it touches, so
        # everything else here is a harmless no-op response just to keep that endpoint's own
        # code moving without a 500.
        if path.startswith("/storage/v1/object/list/"):
            return httpx.Response(200, json=[])
        if path.startswith("/storage/v1/object/") and method == "DELETE":
            return httpx.Response(200, json={})
        if path.startswith("/auth/v1/admin/users/") and method == "DELETE":
            return httpx.Response(200, json={})
        if path.startswith("/rest/v1/") and method in ("PATCH", "DELETE"):
            return httpx.Response(200, json=[], headers={"content-range": "0-0/0"})

        return httpx.Response(404, json={"message": "not found"})


def reset(fake):
    fake.chats.clear()
    fake.shares.clear()
    fake.invites.clear()
    fake.insert_calls = 0
    fake.view_rpc_calls = 0
    fake.seed_chat(CHAT_1, UID_A, "My doubt chat", make_messages(3))
    fake.seed_chat(CHAT_2, UID_A, "Another chat", make_messages(2))
    fake.seed_chat(CHAT_B, UID_B, "B's private chat", make_messages(2))
    # Each test function below is its own isolated scenario against POST /shares' real, strict
    # 10/hour-per-account rate limit -- without clearing buckets here, the handful of calls each
    # test makes would accumulate ACROSS test functions within this one process run and trip a
    # 429 well before reaching the later tests (confirmed: ~15 total calls across every test
    # function here, past the 10/hour cap). test_rate_limit_spec itself (which checks the spec
    # number, not real throttling behavior) deliberately never calls reset(), so it's unaffected.
    server._rate_buckets.clear()
    server._rate_windows.clear()


# pytest-only: lets these same test_ functions (written for, and still runnable via, `python
# test_chat_shares.py`'s __main__ below) also run under plain `pytest`, without changing the
# tests or __main__ themselves. Function-scoped is safe -- every test that needs clean state
# already calls reset(fake) itself at the start (see reset()'s own comment on why that matters).
@pytest.fixture
def fake():
    before = len(_failed)
    f = FakeSupabase()
    yield f
    assert_no_new_check_failures(_failed, before)


@pytest.fixture
def client(fake):
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    return TestClient(server.app)


def test_unauthenticated(client):
    print("\n# every owner-only route requires a verified session")
    check("POST /shares, no token -> 401", client.post("/shares", json={"chat_id": CHAT_1}).status_code == 401)
    check("GET /shares, no token -> 401", client.get("/shares").status_code == 401)
    check("POST /shares/x/update, no token -> 401", client.post("/shares/x/update").status_code == 401)
    check("DELETE /shares/x, no token -> 401", client.delete("/shares/x").status_code == 401)


def test_create_snapshot_fields(client, fake):
    print("\n# create: snapshot keeps only role/text/time, text unaltered, attachments stripped")
    reset(fake)
    r = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a"))
    check("201-ish create succeeds", r.status_code == 200, r.text)
    data = r.json()
    check("response has id/url/created_at/updated_at/visibility", set(data.keys()) == {"id", "url", "created_at", "updated_at", "visibility"}, data)
    check("default visibility is public", data["visibility"] == "public", data)
    check("url is a relative /share/<id> path (no hardcoded origin)", data["url"] == f"/share/{data['id']}", data["url"])

    row = fake.shares[data["id"]]
    check("row's own user_id/chat_id are set correctly", row["user_id"] == UID_A and row["chat_id"] == CHAT_1, row)
    snap = row["snapshot"]
    check("snapshot title matches the chat's title", snap["title"] == "My doubt chat", snap)
    check("snapshot has exactly as many messages as the chat", len(snap["messages"]) == 3, snap)
    original = fake.chats[CHAT_1]["messages"]
    for i, m in enumerate(snap["messages"]):
        # Only the user messages in make_messages() carry a pdf/pdfName -- those two extra keys
        # are the one deliberate exception to the strip (see _build_share_snapshot): a shared
        # chat still shows the file-attachment card, by name only.
        want_keys = {"role", "text", "time", "hasPdf", "pdfName"} if original[i].get("pdf") else {"role", "text", "time"}
        check(f"message {i}: only role/text/time(/hasPdf/pdfName for a PDF message) present", set(m.keys()) == want_keys, m)
        check(f"message {i}: text is byte-for-byte unaltered", m["text"] == original[i]["text"], (m["text"], original[i]["text"]))
        check(f"message {i}: role/time preserved", m["role"] == original[i]["role"] and m["time"] == original[i]["time"], m)
        if original[i].get("pdf"):
            check(f"message {i}: pdfName carried through, hasPdf set", m["pdfName"] == original[i]["pdfName"] and m["hasPdf"] is True, m)
    check("no image/diagram/ncertQuotes/versions/plannerCard field, nor the pdf storage reference, anywhere in the snapshot",
          "image" not in json.dumps(snap) and "ncertQuotes" not in json.dumps(snap)
          and "plannerCard" not in json.dumps(snap) and "private-upload" not in json.dumps(snap)
          and "private.pdf" not in json.dumps(snap), snap)
    check("the PDF's filename IS visible in the snapshot (the one deliberate exception)", "notes.pdf" in json.dumps(snap), snap)


def test_ownership_enforced(client, fake):
    print("\n# a chat owned by someone else is simply not found, never a distinguishing error")
    reset(fake)
    r = client.post("/shares", json={"chat_id": CHAT_B}, headers=auth("token-a"))
    check("sharing another user's chat_id -> 404", r.status_code == 404, r.text)
    check("fake store got no new share row", len(fake.shares) == 0, fake.shares)


def test_invalid_chat_id(client, fake):
    print("\n# a non-uuid chat_id is rejected before any lookup")
    reset(fake)
    r = client.post("/shares", json={"chat_id": "not-a-uuid"}, headers=auth("token-a"))
    check("non-uuid chat_id -> 400", r.status_code == 400, r.text)


def test_create_idempotent(client, fake):
    print("\n# re-sharing an already-shared chat returns the SAME share, not a new one")
    reset(fake)
    r1 = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a"))
    r2 = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a"))
    check("both calls succeed", r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text))
    check("same share id both times", r1.json()["id"] == r2.json()["id"], (r1.json(), r2.json()))
    check("only one row was ever inserted", fake.insert_calls == 1, fake.insert_calls)


def test_create_race_on_insert_returns_existing_not_500(client, fake):
    print("\n# a race on INSERT (409/23505 naming chat_id+user_id, from the future partial unique "
          "index) is resolved like the early idempotent read: re-read and return the other "
          "request's share, never a 500 -- works today even though that index doesn't exist yet")
    reset(fake)
    winner_time = "2026-12-20T10:00:00+00:00"
    fake.force_insert_conflict = {
        "kind": "chat_pair",
        "winner": {
            "id": "concurrent-winner-id", "user_id": UID_A, "chat_id": CHAT_1, "title": "My doubt chat",
            "snapshot": {"title": "My doubt chat", "messages": []},
            "created_at": winner_time, "updated_at": winner_time, "revoked_at": None, "view_count": 0,
            "visibility": "public",
        },
    }
    r = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a"))
    check("race on insert still returns 200, never a 500", r.status_code == 200, r.text)
    check("returns the OTHER (concurrent) request's share, not a fresh one", r.json()["id"] == "concurrent-winner-id", r.json())
    check("the losing insert was never counted as a successful row", fake.insert_calls == 0, fake.insert_calls)


def test_create_id_pkey_conflict_still_id_taken(client, fake):
    print("\n# a genuine id-pkey collision (409/23505 naming id, not chat_id) keeps today's "
          "behavior: id_taken, so chat.html's existing retry-with-a-new-id flow is untouched")
    reset(fake)
    fake.force_insert_conflict = {"kind": "id_pkey"}
    r = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a"))
    check("id-pkey conflict -> 409 id_taken", r.status_code == 409 and r.json().get("detail") == "id_taken", r.text)
    check("nothing was inserted", fake.insert_calls == 0, fake.insert_calls)


def test_message_count_cap(client, fake):
    print("\n# more than 300 messages is rejected, not truncated")
    reset(fake)
    fake.seed_chat(CHAT_1, UID_A, "Huge chat", make_messages(301))
    r = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a"))
    check("301 messages -> 400", r.status_code == 400, r.text)
    check("nothing was inserted", fake.insert_calls == 0, fake.insert_calls)


def test_snapshot_byte_cap(client, fake):
    print("\n# a snapshot over 500 KB is rejected, not truncated")
    reset(fake)
    big_messages = [{"role": "user", "text": "x" * 600_000, "time": "2026-12-01T10:00:00+00:00"}]
    fake.seed_chat(CHAT_1, UID_A, "Huge message", big_messages)
    r = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a"))
    check("600 KB single message -> 400", r.status_code == 400, r.text)
    check("nothing was inserted", fake.insert_calls == 0, fake.insert_calls)


def test_active_share_limit(client, fake):
    print("\n# the 50-active-shares-per-user ceiling blocks a 51st NEW share (but not a repeat of an existing one)")
    reset(fake)
    now = "2026-12-01T10:00:00+00:00"
    for i in range(50):
        sid = f"seed-{i}"
        fake.shares[sid] = {
            "id": sid, "user_id": UID_A, "chat_id": f"99999999-0000-4000-8000-{i:012d}",
            "title": "t", "snapshot": {"title": "t", "messages": []},
            "created_at": now, "updated_at": now, "revoked_at": None, "view_count": 0,
        }
    r = client.post("/shares", json={"chat_id": CHAT_2}, headers=auth("token-a"))
    check("51st distinct share -> 400 (limit)", r.status_code == 400, r.text)

    fake.shares["seed-0"]["revoked_at"] = now  # one of the 50 is unshared -> room for one more
    r2 = client.post("/shares", json={"chat_id": CHAT_2}, headers=auth("token-a"))
    check("after unsharing one, a new share succeeds", r2.status_code == 200, r2.text)


def test_update_keeps_id_replaces_snapshot(client, fake):
    print("\n# update replaces the snapshot with the chat's CURRENT messages, same id")
    reset(fake)
    created = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a")).json()
    share_id = created["id"]

    fake.chats[CHAT_1]["messages"] = fake.chats[CHAT_1]["messages"] + [
        {"role": "ai", "text": "a brand new message sent after sharing", "time": "2026-12-05T10:00:00+00:00"}
    ]
    other = client.post(f"/shares/{share_id}/update", headers=auth("token-b"))
    check("a non-owner cannot update someone else's share", other.status_code == 404, other.text)

    r = client.post(f"/shares/{share_id}/update", headers=auth("token-a"))
    check("owner update succeeds", r.status_code == 200, r.text)
    check("id is unchanged", r.json()["id"] == share_id, r.json())
    check("updated_at advanced past created_at", r.json()["updated_at"] >= created["updated_at"], (r.json(), created))
    check("stored snapshot now has 4 messages, including the new one",
          len(fake.shares[share_id]["snapshot"]["messages"]) == 4
          and fake.shares[share_id]["snapshot"]["messages"][-1]["text"] == "a brand new message sent after sharing",
          fake.shares[share_id]["snapshot"])


def test_unshare_then_public_404(client, fake):
    print("\n# DELETE revokes; the public link then 404s identically to an unknown id")
    reset(fake)
    created = client.post("/shares", json={"chat_id": CHAT_1, "visibility": "people"}, headers=auth("token-a")).json()
    share_id = created["id"]
    client.post(f"/shares/{share_id}/invites", json={"email": EMAILS[UID_C]}, headers=auth("token-a"))

    before = client.get(f"/public/shares/{share_id}", headers=auth("token-c"))
    check("the invited viewer can read it before unsharing", before.status_code == 200, before.text)

    other_delete = client.delete(f"/shares/{share_id}", headers=auth("token-b"))
    check("a non-owner cannot delete someone else's share", other_delete.status_code == 404, other_delete.text)

    r = client.delete(f"/shares/{share_id}", headers=auth("token-a"))
    check("owner delete (unshare) succeeds", r.status_code == 200, r.text)
    check("unsharing also removed the invite", not [i for i in fake.invites if i["share_id"] == share_id], fake.invites)

    after = client.get(f"/public/shares/{share_id}")
    unknown = client.get("/public/shares/totally-unknown-id")
    check("revoked share's public link -> 404", after.status_code == 404, after.text)
    check("unknown id -> 404, same status as a revoked one", unknown.status_code == after.status_code, (unknown.status_code, after.status_code))
    check("both 404 bodies are identical (no distinguishable 'revoked' vs 'never existed')", after.json() == unknown.json(), (after.json(), unknown.json()))


def test_public_response_shape_and_caching(client, fake):
    print("\n# public response carries ONLY title/messages/created_at/updated_at, and never caches")
    reset(fake)
    created = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a")).json()
    r = client.get(f"/public/shares/{created['id']}")
    check("200 OK", r.status_code == 200, r.text)
    data = r.json()
    check("response has exactly title/messages/created_at/updated_at/visibility, nothing else",
          set(data.keys()) == {"title", "messages", "created_at", "updated_at", "visibility"}, data)
    check("visibility is public (the default)", data["visibility"] == "public", data)
    check("no user_id/chat_id/view_count/email leaks anywhere in the body", "user_id" not in json.dumps(data) and "chat_id" not in json.dumps(data) and "view_count" not in json.dumps(data), data)
    check("Cache-Control: no-store is set", r.headers.get("cache-control") == "no-store", dict(r.headers))

    r404 = client.get("/public/shares/unknown-id")
    check("a 404 also sets Cache-Control: no-store", r404.headers.get("cache-control") == "no-store", dict(r404.headers))


def test_view_count_increments(client, fake):
    print("\n# each public view increments view_count (via the atomic RPC, never a stale read-then-write)")
    reset(fake)
    created = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a")).json()
    share_id = created["id"]
    check("view_count starts at 0", fake.shares[share_id]["view_count"] == 0, fake.shares[share_id])
    for _ in range(3):
        client.get(f"/public/shares/{share_id}")
    check("view_count is 3 after 3 views", fake.shares[share_id]["view_count"] == 3, fake.shares[share_id])
    check("the RPC (not a direct PATCH race) is what's doing the incrementing", fake.view_rpc_calls == 3, fake.view_rpc_calls)


def test_list_shares(client, fake):
    print("\n# GET /shares lists only the caller's own ACTIVE shares, with the right fields")
    reset(fake)
    created = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a")).json()
    client.post("/shares", json={"chat_id": CHAT_2}, headers=auth("token-a"))
    client.delete(f"/shares/{created['id']}", headers=auth("token-a"))

    r = client.get("/shares", headers=auth("token-a"))
    check("200 OK", r.status_code == 200, r.text)
    shares = r.json()["shares"]
    check("only the still-active share is listed (the unshared one is excluded)", len(shares) == 1 and shares[0]["chat_id"] == CHAT_2, shares)
    check("each row has exactly id/chat_id/title/created_at/updated_at/view_count/message_count/visibility/invite_count",
          set(shares[0].keys()) == {"id", "chat_id", "title", "created_at", "updated_at", "view_count", "message_count", "visibility", "invite_count"}, shares[0])
    check("message_count matches the snapshot (CHAT_2 has 2 messages)", shares[0]["message_count"] == 2, shares[0])
    check("a public share's invite_count is 0", shares[0]["invite_count"] == 0, shares[0])

    rb = client.get("/shares", headers=auth("token-b"))
    check("user B's own (empty) share list never sees A's shares", rb.json()["shares"] == [], rb.json())


def test_single_delete_revokes_share(client, fake):
    print("\n# deleting a single chat revokes its share and blanks the snapshot; public link 404s")
    reset(fake)
    created = client.post("/shares", json={"chat_id": CHAT_1, "visibility": "people"}, headers=auth("token-a")).json()
    share_id = created["id"]
    client.post(f"/shares/{share_id}/invites", json={"email": EMAILS[UID_C]}, headers=auth("token-a"))

    before = client.get(f"/public/shares/{share_id}", headers=auth("token-c"))
    check("the invited viewer can read it before the chat is deleted", before.status_code == 200, before.text)

    r = client.post("/chats/delete", json={"chat_ids": [CHAT_1]}, headers=auth("token-a"))
    check("delete succeeds", r.status_code == 200, r.text)
    check("response reports 1 deleted, 1 share revoked", r.json() == {"deleted": 1, "shares_revoked": 1}, r.json())
    check("the chat row is actually gone", CHAT_1 not in fake.chats, fake.chats)
    check("the share row itself still exists but is revoked", fake.shares[share_id]["revoked_at"] is not None, fake.shares[share_id])
    check("the snapshot content was blanked, not just the chat", fake.shares[share_id]["snapshot"] == {}, fake.shares[share_id])
    check("deleting the chat also removed its invite", not [i for i in fake.invites if i["share_id"] == share_id], fake.invites)

    after = client.get(f"/public/shares/{share_id}")
    check("public link now 404s, same as any revoked share", after.status_code == 404, after.text)


def test_bulk_delete_revokes_shares(client, fake):
    print("\n# deleting several chats at once (bulk/'delete all') revokes every one of their shares")
    reset(fake)
    s1 = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a")).json()
    s2 = client.post("/shares", json={"chat_id": CHAT_2}, headers=auth("token-a")).json()

    r = client.post("/chats/delete", json={"chat_ids": [CHAT_1, CHAT_2]}, headers=auth("token-a"))
    check("bulk delete succeeds", r.status_code == 200, r.text)
    check("both chats deleted, both shares revoked", r.json() == {"deleted": 2, "shares_revoked": 2}, r.json())
    check("CHAT_1's share is revoked", fake.shares[s1["id"]]["revoked_at"] is not None, fake.shares[s1["id"]])
    check("CHAT_2's share is revoked", fake.shares[s2["id"]]["revoked_at"] is not None, fake.shares[s2["id"]])
    check("both public links now 404", client.get(f"/public/shares/{s1['id']}").status_code == 404 and client.get(f"/public/shares/{s2['id']}").status_code == 404)


def test_delete_ownership_enforced(client, fake):
    print("\n# deleting a chat_id you don't own neither deletes it nor touches its share")
    reset(fake)
    b_share = client.post("/shares", json={"chat_id": CHAT_B}, headers=auth("token-b")).json()

    r = client.post("/chats/delete", json={"chat_ids": [CHAT_B]}, headers=auth("token-a"))
    check("request itself still succeeds (silently deletes nothing)", r.status_code == 200, r.text)
    check("nothing was actually deleted", r.json() == {"deleted": 0, "shares_revoked": 0}, r.json())
    check("B's chat still exists", CHAT_B in fake.chats, fake.chats)
    check("B's share is still active", fake.shares[b_share["id"]].get("revoked_at") is None, fake.shares[b_share["id"]])
    check("B's public link still works", client.get(f"/public/shares/{b_share['id']}").status_code == 200)


def test_account_delete_revokes_shares(client, fake):
    print("\n# deleting your account revokes every one of your shares too; public link 404s")
    reset(fake)
    created = client.post("/shares", json={"chat_id": CHAT_1, "visibility": "people"}, headers=auth("token-a")).json()
    share_id = created["id"]
    client.post(f"/shares/{share_id}/invites", json={"email": EMAILS[UID_C]}, headers=auth("token-a"))

    r = client.post("/account/delete", json={"confirm": "DELETE"}, headers=auth("token-a"))
    check("account delete succeeds", r.status_code == 200, r.text)
    check("the share is revoked as part of account deletion", fake.shares[share_id]["revoked_at"] is not None, fake.shares[share_id])
    check("account deletion also removed its invite", not [i for i in fake.invites if i["share_id"] == share_id], fake.invites)

    after = client.get(f"/public/shares/{share_id}")
    check("public link 404s once the account (and its shares) are gone", after.status_code == 404, after.text)


def test_rate_limit_spec(client):
    print("\n# POST /shares has its own real rate limit (10/hour, by account)")
    found = {}
    for route in server.app.routes:
        if not getattr(route, "dependant", None):
            continue
        for dep in route.dependant.dependencies:
            spec = getattr(dep.call, "rate_limit_spec", None)
            if spec:
                for method in route.methods:
                    found[(method, route.path)] = spec
    create_spec = found.get(("POST", "/shares"))
    public_spec = found.get(("GET", "/public/shares/{share_id}"))
    invite_spec = found.get(("POST", "/shares/{share_id}/invites"))
    check("POST /shares: 10/hour, keyed by account", create_spec == (10, 3600, "account"), create_spec)
    check("GET /public/shares/{id}: rate-limited by IP (logged-out traffic has no account)", public_spec is not None and public_spec[2] == "ip", public_spec)
    check("POST /shares/{id}/invites: 30/hour, keyed by account", invite_spec == (30, 3600, "account"), invite_spec)


def test_visibility_create_and_switch(client, fake):
    print("\n# visibility is chosen at creation and can be switched later; same link either way")
    reset(fake)
    r = client.post("/shares", json={"chat_id": CHAT_1, "visibility": "people"}, headers=auth("token-a"))
    check("create with visibility=people succeeds", r.status_code == 200, r.text)
    data = r.json()
    check("stored visibility is people", data["visibility"] == "people" and fake.shares[data["id"]]["visibility"] == "people", data)
    share_id = data["id"]

    r2 = client.post("/shares", json={"chat_id": CHAT_1, "visibility": "public"}, headers=auth("token-a"))
    check("re-opening an already-shared chat returns the SAME link, not reset to public", r2.json()["id"] == share_id and r2.json()["visibility"] == "people", r2.json())

    bad = client.post("/shares", json={"chat_id": CHAT_2, "visibility": "nonsense"}, headers=auth("token-a"))
    check("an invalid visibility value is rejected", bad.status_code == 400, bad.text)

    p1 = client.patch(f"/shares/{share_id}", json={"visibility": "public"}, headers=auth("token-a"))
    check("switching to public succeeds", p1.status_code == 200 and p1.json()["visibility"] == "public", p1.text)
    check("same link, same id -- just the mode changed", fake.shares[share_id]["id"] == share_id, fake.shares[share_id])

    p2 = client.patch(f"/shares/{share_id}", json={"visibility": "people"}, headers=auth("token-a"))
    check("switching back to people succeeds", p2.status_code == 200 and p2.json()["visibility"] == "people", p2.text)

    other = client.patch(f"/shares/{share_id}", json={"visibility": "public"}, headers=auth("token-b"))
    check("a non-owner cannot switch someone else's share", other.status_code == 404, other.text)

    bad_value = client.patch(f"/shares/{share_id}", json={"visibility": "secret"}, headers=auth("token-a"))
    check("an invalid value on PATCH is also rejected", bad_value.status_code == 400, bad_value.text)


def test_invite_crud_and_caps(client, fake):
    print("\n# invite create/list/remove, the 20-per-share cap, duplicate/self/invalid-email rejection")
    reset(fake)
    share_id = client.post("/shares", json={"chat_id": CHAT_1, "visibility": "people"}, headers=auth("token-a")).json()["id"]

    bad_email = client.post(f"/shares/{share_id}/invites", json={"email": "not-an-email"}, headers=auth("token-a"))
    check("an invalid email format is rejected", bad_email.status_code == 400, bad_email.text)

    self_invite = client.post(f"/shares/{share_id}/invites", json={"email": EMAILS[UID_A]}, headers=auth("token-a"))
    check("inviting yourself is rejected", self_invite.status_code == 400, self_invite.text)

    r = client.post(f"/shares/{share_id}/invites", json={"email": "  " + EMAILS[UID_C].upper() + "  "}, headers=auth("token-a"))
    check("invite succeeds, email trimmed+lowercased", r.status_code == 200 and r.json()["email"] == EMAILS[UID_C], r.text)

    dup = client.post(f"/shares/{share_id}/invites", json={"email": EMAILS[UID_C]}, headers=auth("token-a"))
    check("inviting the same person twice is rejected", dup.status_code == 400, dup.text)

    other = client.post(f"/shares/{share_id}/invites", json={"email": "someone@example.com"}, headers=auth("token-b"))
    check("a non-owner can't invite anyone to someone else's share", other.status_code == 404, other.text)

    listed = client.get(f"/shares/{share_id}/invites", headers=auth("token-a"))
    check("GET invites lists exactly the one invite", listed.json()["invites"] and len(listed.json()["invites"]) == 1 and listed.json()["invites"][0]["email"] == EMAILS[UID_C], listed.json())

    shares_list = client.get("/shares", headers=auth("token-a")).json()["shares"]
    check("GET /shares reports invite_count=1 for this people share (Settings 'Mode' column)",
          next(s for s in shares_list if s["id"] == share_id)["invite_count"] == 1, shares_list)

    for i in range(19):
        client.post(f"/shares/{share_id}/invites", json={"email": f"person{i}@example.com"}, headers=auth("token-a"))
    check("20 invitees now on this share", len(fake.invites) == 20, len(fake.invites))
    capped = client.post(f"/shares/{share_id}/invites", json={"email": "one-too-many@example.com"}, headers=auth("token-a"))
    check("the 21st invite is rejected (20-per-share cap)", capped.status_code == 400, capped.text)

    removed = client.delete(f"/shares/{share_id}/invites/{EMAILS[UID_C]}", headers=auth("token-a"))
    check("removing an invite succeeds", removed.status_code == 200, removed.text)
    check("19 invitees left", len(fake.invites) == 19, len(fake.invites))
    missing = client.delete(f"/shares/{share_id}/invites/not-invited@example.com", headers=auth("token-a"))
    check("removing someone who was never invited -> 404", missing.status_code == 404, missing.text)


def test_people_share_access_control(client, fake):
    print("\n# only the owner or an invited, VERIFIED email can read a 'people' share")
    reset(fake)
    share_id = client.post("/shares", json={"chat_id": CHAT_1, "visibility": "people"}, headers=auth("token-a")).json()["id"]
    client.post(f"/shares/{share_id}/invites", json={"email": EMAILS[UID_C]}, headers=auth("token-a"))

    owner = client.get(f"/public/shares/{share_id}", headers=auth("token-a"))
    check("owner can always read their own people-share", owner.status_code == 200 and owner.json().get("is_owner") is True, owner.text)

    invitee = client.get(f"/public/shares/{share_id}", headers=auth("token-c"))
    check("the invited, verified email can read it", invitee.status_code == 200, invitee.text)
    check("visibility is disclosed to a successful viewer (for the 'shared with you' bar)", invitee.json().get("visibility") == "people", invitee.json())
    check("an invitee is never flagged as owner and never gets chat_id", "is_owner" not in invitee.json() and "chat_id" not in invitee.json(), invitee.json())

    non_invitee = client.get(f"/public/shares/{share_id}", headers=auth("token-b"))
    check("a logged-in but non-invited user -> 403 no_access", non_invitee.status_code == 403 and non_invitee.json().get("detail") == "no_access", non_invitee.text)

    logged_out = client.get(f"/public/shares/{share_id}")
    check("logged out entirely -> 401 login_required", logged_out.status_code == 401 and logged_out.json().get("detail") == "login_required", logged_out.text)

    garbage = client.get(f"/public/shares/{share_id}", headers=auth("not-a-real-token"))
    check("an invalid/unverifiable token behaves like logged out -- 401 login_required", garbage.status_code == 401 and garbage.json().get("detail") == "login_required", garbage.text)

    check("no invite list, emails or user_id anywhere in a successful response", "invite" not in json.dumps(invitee.json()).lower() and EMAILS[UID_A] not in json.dumps(owner.json()) and "user_id" not in json.dumps(owner.json()), (owner.json(), invitee.json()))


def test_remove_invite_cuts_access_immediately(client, fake):
    print("\n# removing an invite cuts off that person's access right away, nothing else needed")
    reset(fake)
    share_id = client.post("/shares", json={"chat_id": CHAT_1, "visibility": "people"}, headers=auth("token-a")).json()["id"]
    client.post(f"/shares/{share_id}/invites", json={"email": EMAILS[UID_C]}, headers=auth("token-a"))

    before = client.get(f"/public/shares/{share_id}", headers=auth("token-c"))
    check("invitee can read it before being removed", before.status_code == 200, before.text)

    client.delete(f"/shares/{share_id}/invites/{EMAILS[UID_C]}", headers=auth("token-a"))

    after = client.get(f"/public/shares/{share_id}", headers=auth("token-c"))
    check("the exact same request now 403s no_access, right away", after.status_code == 403 and after.json().get("detail") == "no_access", after.text)
    check("the share itself is still active (public link / owner view unaffected)", client.get(f"/public/shares/{share_id}", headers=auth("token-a")).status_code == 200)


def test_public_owner_fields(client, fake):
    print("\n# GET /public/shares/{id} adds is_owner+chat_id ONLY for the verified owner's own token")
    reset(fake)
    created = client.post("/shares", json={"chat_id": CHAT_1}, headers=auth("token-a")).json()
    share_id = created["id"]

    owner = client.get(f"/public/shares/{share_id}", headers=auth("token-a"))
    check("owner request -> 200", owner.status_code == 200, owner.text)
    owner_data = owner.json()
    check("owner gets is_owner=true", owner_data.get("is_owner") is True, owner_data)
    check("owner gets the real chat_id back", owner_data.get("chat_id") == CHAT_1, owner_data)

    non_owner = client.get(f"/public/shares/{share_id}", headers=auth("token-b")).json()
    check("a different logged-in user gets neither field", "is_owner" not in non_owner and "chat_id" not in non_owner, non_owner)

    logged_out = client.get(f"/public/shares/{share_id}").json()
    check("no token at all -> neither field", "is_owner" not in logged_out and "chat_id" not in logged_out, logged_out)

    garbage_token = client.get(f"/public/shares/{share_id}", headers=auth("not-a-real-token")).json()
    check("an invalid/expired token behaves like no token -- neither field, never a 401", "is_owner" not in garbage_token and "chat_id" not in garbage_token, garbage_token)

    check("owner's own user_id is still never echoed back anywhere in the body", "user_id" not in json.dumps(owner_data), owner_data)


def test_share_mode_in_chat_html_static():
    print("\n# the read-only view lives inside chat.html itself now, not a separate share.html")
    base = os.path.dirname(os.path.abspath(__file__))
    # chat.html's big inline <script>/<style> blocks now live in chat.app.js/chat.app.css (see
    # tools/extract_chat_inline.py) -- this stitches them back in at the same positions so every
    # check below still finds the same text it always did.
    from conftest import read_chat_html_combined
    chat_html = read_chat_html_combined(base)
    with open(os.path.join(base, "vercel.json"), encoding="utf-8") as f:
        vercel_json = f.read()

    check("share.html no longer exists as a separate file", not os.path.exists(os.path.join(base, "share.html")))
    check("vercel.json rewrites /share/:id to chat.html, not a standalone share.html",
          '"source": "/share/:id"' in vercel_json and '"destination": "/chat.html"' in vercel_json, vercel_json)

    check("chat.html detects share mode from the /share/<id> path", "SHARE_MODE" in chat_html and "SHARE_PATH_MATCH" in chat_html)
    check("chat.html fetches the public share endpoint for share mode", "/public/shares/" in chat_html)
    check("share mode's footer bar (replaces the composer) is in the markup", 'id="shareFooterBar"' in chat_html)
    check("share mode's loading skeleton and unavailable states are in the markup",
          'id="shareLoadingSkeleton"' in chat_html and 'id="shareUnavailable"' in chat_html)

    # noindex must NOT be a static <head> tag -- this exact file is also served, unchanged, at
    # the real /chat.html, where a static noindex would get the whole app deindexed. It's only
    # ever injected at runtime, in share mode, via injectShareHeadTags().
    head = chat_html.split('</head>')[0]
    check('no static <meta name="robots" ...> in <head> (would deindex the real /chat.html too)', 'name="robots"' not in head, head[:4000])
    check("noindex is injected at runtime instead, only in share mode", "injectShareHeadTags" in chat_html and "noindex,nofollow" in chat_html)

    # The asset-path bug this task fixes: every src/href that used to be relative (broken once
    # the SAME file is served at /share/<id>, whose "directory" is /share/, not /) is now
    # root-absolute, so it resolves identically at /chat.html and /share/<id>.
    check('no relative src="assets/..." left', 'src="assets/' not in chat_html)
    check('no relative href="assets/..." left', 'href="assets/' not in chat_html)
    check('no "./"-relative src=/href= left', 'src="./' not in chat_html and "src='./" not in chat_html and 'href="./' not in chat_html and "href='./" not in chat_html)

    # A real top-level Share button in the header, not just inside the "..." menu -- with a
    # compact (icon-only, no label text) form for narrow screens.
    check('header has a standalone #headerShareBtn, not just the chat-menu "Share" option', 'id="headerShareBtn"' in chat_html)
    check("header Share button opens the same popover as the chat menu's Share option", 'onclick="toggleShareDialog(currentId, this)"' in chat_html and "openShareDialog(currentId)" in chat_html)
    check("mobile breakpoint hides the Share button's text label (icon-only)", '.header-share-label { display: none; }' in chat_html)

    # Share mode: a muted time + hover copy icon per message (read-only otherwise -- no retry/
    # edit/follow-up anywhere in that render path).
    check("share mode has its own minimal per-message actions (time + copy icon)", "function buildShareActionsDiv" in chat_html)
    check("share-mode messages still show no retry button", "buildShareActionsDiv" in chat_html and 'title="Retry"' in chat_html and "SHARE_MODE ? buildShareActionsDiv" in chat_html)

    # Settings > Account "Shared chats" list: exact empty-state copy, and the title is a real
    # link (not inert text) to the share page.
    check('Settings section heading is "Shared chats"', '>Shared chats<' in chat_html)
    check('empty state reads exactly "No shared chats yet"', 'No shared chats yet' in chat_html)
    check("each row's title is a clickable link to its /share/<id> page", 'class="sessions-device-name" href=' in chat_html)

    # Share popover: a small anchored popover, not a full-screen centered modal -- no overlay
    # on desktop (closeSharePopover/shareOutsideClickHandler instead), Escape closes it, and
    # switching chats closes it too.
    check("no full-screen modal overlay left (the old #shareModal is gone)", 'id="shareModal"' not in chat_html)
    check("share popover has no fixed full-viewport overlay backdrop by default", '.share-popover-backdrop { display: none;' in chat_html)
    check("popover closes on outside click, Escape, and switching chats",
          "shareOutsideClickHandler" in chat_html and "function shareEscHandler" in chat_html
          and "closeSharePopover();" in chat_html)
    check("popover becomes a bottom sheet with a light backdrop below 620px",
          "@media (max-width: 620px)" in chat_html and ".share-popover-backdrop.visible { display: block; }" in chat_html)

    # Two-way visibility, no 'Private' option: Specific people/Public, each with its own muted
    # one-line description; no active share shows the placeholder instead of any option's title.
    check("visibility dropdown offers only Specific people/Public titles with a muted description each, no Private option",
          "Specific people" in chat_html and "Public" in chat_html
          and "Only the emails you invite" in chat_html and "Anyone with the link can view a read-only copy" in chat_html
          and "{ value: 'private'" not in chat_html)
    check('no active share shows the "Choose who can view" placeholder, not a selected option',
          "Choose who can view" in chat_html and "SHARE_VISIBILITY_PLACEHOLDER" in chat_html)
    check("same-value visibility selection is a deliberate no-op", "if (value === currentMode) return;" in chat_html)
    check("share dialog shows the exact required note", "Anyone with access can read a copy of this chat up to now. Attachments are not included. Do not share anything you would not post publicly." in chat_html)
    turnoff_lines = [l for l in chat_html.splitlines() if "turnoff" in l.lower()]
    check('an active share offers a muted, red-free "Turn off sharing" text button',
          "Turn off sharing" in chat_html and "function turnOffSharing" in chat_html and turnoff_lines
          and not any("#ef4444" in l for l in turnoff_lines), turnoff_lines)
    check("the share id is generated client-side (crypto.getRandomValues, 16 bytes, base64url, 22 chars) for an instant link",
          "function generateShareId" in chat_html and "crypto.getRandomValues" in chat_html and "new Uint8Array(16)" in chat_html)

    # Specific people: email input + Invite, "People with access" list, owner shown first.
    check("Specific people mode has an email input and Invite button", 'id="shareInviteEmailInput"' in chat_html and 'id="shareInviteBtn"' in chat_html)
    check('no email sender exists, so the popover says to send the link yourself', 'Send this link to the people you invited' in chat_html)
    check('"People with access" list exists and lists the owner first as "You (owner)"',
          "People with access" in chat_html and "You (owner)" in chat_html)
    check("each invited person has a Remove button", "share-people-remove-btn" in chat_html)

    # Copy link / Copied, last-updated + Update shared chat, and the newer-messages notice.
    check('Copy link button becomes "Copied" for 2 seconds', "Copy link" in chat_html and "'Copied'" in chat_html and "2000);" in chat_html)
    check('"Update shared chat" and a last-updated line are both present', "Update shared chat" in chat_html and "Last updated" in chat_html)
    check('the "newer messages than the shared copy" notice is present', "newer messages than the shared copy" in chat_html)

    # Share view ('people' mode): logged-out sign-in prompt (with a safe, same-origin ?redirect=
    # back to this exact share URL), and the "shared with you" bar for an invited viewer -- no
    # composer/input box anywhere in share mode regardless of mode.
    check('logged-out "people" share viewer sees a sign-in prompt with the exact required text',
          'Sign in with the email this chat was shared with' in chat_html and "function showShareSignInPrompt" in chat_html)
    check("the sign-in button returns to this exact share URL after login", "/login.html?redirect=" in chat_html and "window.location.pathname" in chat_html)
    check('invited viewer sees "This chat was shared with you." + "Go to your chats"', "This chat was shared with you." in chat_html and "Go to your chats" in chat_html)
    check("share mode never shows the composer/input box in any of its states",
          "document.getElementById('inputArea').style.display = 'none';" in chat_html)

    # Share view ('people' mode): a signed-in but non-invited viewer (403 no_access) sees "You
    # need access" naming their own signed-in email, with Switch account / Go to your chats.
    check('a signed-in non-invited viewer sees "You need access" naming their signed-in email',
          "You need access" in chat_html and 'id="shareNeedsAccessEmail"' in chat_html
          and "Ask the owner to invite this email, or switch account." in chat_html)
    check('"You need access" offers Switch account and Go to your chats',
          'id="shareNeedsAccessSwitchBtn">Switch account' in chat_html and 'id="shareNeedsAccessChatsBtn">Go to your chats' in chat_html)
    check("Switch account signs out before returning to login with the same ?redirect=",
          "function showShareNeedsAccess" in chat_html and "await client.auth.signOut();" in chat_html)
    check("initShareMode treats a 403 no_access response as showShareNeedsAccess, not showShareUnavailable",
          "if (data.detail === 'no_access') { showShareNeedsAccess(session.user.email); return; }" in chat_html)

    with open(os.path.join(base, "login.html"), encoding="utf-8") as f:
        login_html = f.read()
    check("login.html reads ?redirect= and validates it's a safe same-origin path", "function safeRedirectTarget" in login_html and "raw.includes('://')" in login_html)
    check("login.html's own post-login redirects all go through safeRedirectTarget()", "window.location.href = safeRedirectTarget()" in login_html)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    fake = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    tc = TestClient(server.app)
    server._rate_buckets.clear()
    server._rate_windows.clear()

    test_unauthenticated(tc)
    test_create_snapshot_fields(tc, fake)
    test_ownership_enforced(tc, fake)
    test_invalid_chat_id(tc, fake)
    test_create_idempotent(tc, fake)
    test_create_race_on_insert_returns_existing_not_500(tc, fake)
    test_create_id_pkey_conflict_still_id_taken(tc, fake)
    test_message_count_cap(tc, fake)
    test_snapshot_byte_cap(tc, fake)
    test_active_share_limit(tc, fake)
    test_update_keeps_id_replaces_snapshot(tc, fake)
    test_unshare_then_public_404(tc, fake)
    test_public_response_shape_and_caching(tc, fake)
    test_view_count_increments(tc, fake)
    test_list_shares(tc, fake)
    test_single_delete_revokes_share(tc, fake)
    test_bulk_delete_revokes_shares(tc, fake)
    test_delete_ownership_enforced(tc, fake)
    test_account_delete_revokes_shares(tc, fake)
    test_visibility_create_and_switch(tc, fake)
    test_invite_crud_and_caps(tc, fake)
    test_people_share_access_control(tc, fake)
    test_remove_invite_cuts_access_immediately(tc, fake)
    test_public_owner_fields(tc, fake)
    test_rate_limit_spec(tc)
    test_share_mode_in_chat_html_static()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
