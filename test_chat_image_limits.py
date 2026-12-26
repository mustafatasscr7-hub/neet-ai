"""Per-plan image-count enforcement on POST /chat (Free=1, Pro/Max=3) -- see MAX_IMAGES_PER_PLAN
and validate_image_limits in server.py. Before this, chatAttachments.ts's maxImagesForPlan() was
the ONLY thing capping how many images a message could carry: a UI gate a modified client (or a
direct API call) could simply bypass, sending any number of images regardless of plan. This proves
the server itself now rejects a request that a tampered client could still send.

Full end-to-end via TestClient (real app, real route, real dependency chain) with only the two
network boundaries stubbed out: Supabase (httpx.MockTransport) and stream_response (so a request
that legitimately passes validation doesn't try to reach a real model provider).

Run with: python test_chat_image_limits.py
"""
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


UID = "aaaaaaaa-0000-4000-8000-00000000000a"
AUTH = {"Authorization": "Bearer token-a"}


def reset():
    server._rate_buckets.clear()
    server._rate_windows.clear()
    server._rate_last_sweep = 0.0


class FakeSupabase:
    """Auth (one fixed token -> UID) plus a user_plan table whose single row this test edits
    in place between calls. Every other table (usage_log and friends, hit by enforce_daily_budget
    on any request that gets past the image check) falls through to an empty-list GET/PATCH --
    enforce_daily_budget treats "no usage row yet" as zero usage, so this never blocks a request
    on its own."""
    def __init__(self):
        self.user_plan_calls = 0
        self.plan_row = {"plan": "free"}

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/auth/v1/user":
            token = request.headers.get("authorization", "")[7:]
            return httpx.Response(200, json={"id": UID}) if token == "token-a" else httpx.Response(401, json={"msg": "bad jwt"})
        if path == "/rest/v1/user_plan":
            self.user_plan_calls += 1
            return httpx.Response(200, json=[dict(self.plan_row)])
        return httpx.Response(200, json=[] if request.method == "GET" else None)


async def fake_stream_response(*args):
    """Stands in for server.stream_response -- a request that passes the image-count check must
    never actually reach a real model provider in this test."""
    yield "ok"


@pytest.fixture
def fake(monkeypatch):
    before = len(_failed)
    f = FakeSupabase()
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(f.handle))
    monkeypatch.setattr(server, "stream_response", fake_stream_response)
    reset()
    yield f
    assert_no_new_check_failures(_failed, before)


@pytest.fixture
def client(fake):
    return TestClient(server.app)


def _images(n):
    return [{"data": "x", "media_type": "image/jpeg"} for _ in range(n)]


def _ask(client, n, extra_images_key="images"):
    body = {"text": "what is this diagram", extra_images_key: _images(n)} if n else {"text": "what is osmosis"}
    return client.post("/chat", json=body, headers=AUTH)


def test_free_plan_image_cap(client, fake):
    print("\n# Free plan: 1 image per message allowed, 2 rejected before any model call")
    fake.plan_row = {"plan": "free"}
    r1 = _ask(client, 1)
    check("exactly at the cap (1) passes", r1.status_code == 200, r1.text)

    r2 = _ask(client, 2)
    check("one over the cap (2) is rejected with 413", r2.status_code == 413, r2.text)
    detail = r2.json().get("detail", {})
    check("error names the actual cap", detail.get("max_images") == 1, detail)
    check("error names the actual count sent", detail.get("count") == 2, detail)

    r10 = _ask(client, 10)
    check("far over the cap (10, what a tampered client could send) is also rejected", r10.status_code == 413, r10.text)


def test_pro_and_max_plan_image_cap(client, fake):
    print("\n# Pro/Max plan: 3 images per message allowed, 4 rejected")
    for plan in ("pro", "max"):
        fake.plan_row = {"plan": plan}
        r_ok = _ask(client, 3)
        check(f"{plan}: exactly at the cap (3) passes", r_ok.status_code == 200, r_ok.text)

        r_over = _ask(client, 4)
        check(f"{plan}: one over the cap (4) is rejected with 413", r_over.status_code == 413, r_over.text)
        check(f"{plan}: error names the plan's real cap (3)", r_over.json().get("detail", {}).get("max_images") == 3, r_over.text)


def test_no_images_never_rejected(client, fake):
    print("\n# a text-only message is never touched by the image-count check, on any plan")
    fake.plan_row = {"plan": "free"}
    r = _ask(client, 0)
    check("text-only message passes on the strictest plan", r.status_code == 200, r.text)


def test_unknown_plan_defaults_to_free_cap():
    print("\n# a plan string get_user_plan could never actually return still gets the strictest cap, not an unlimited default")
    import asyncio

    async def fake_get_user_plan(_uid):
        return "not-a-real-plan"

    original = server.get_user_plan
    server.get_user_plan = fake_get_user_plan
    try:
        try:
            asyncio.run(server.validate_image_limits(_images(2), UID))
            ok = False
        except server.HTTPException as e:
            ok = e.status_code == 413 and e.detail.get("max_images") == 1
        check("an unrecognized plan string is treated as Free (cap 1), not unlimited", ok)
    finally:
        server.get_user_plan = original


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_unknown_plan_defaults_to_free_cap()
    for fn in (test_free_plan_image_cap, test_pro_and_max_plan_image_cap, test_no_images_never_rejected):
        f = FakeSupabase()
        server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(f.handle))
        server.stream_response = fake_stream_response
        reset()
        fn(TestClient(server.app), f)
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
