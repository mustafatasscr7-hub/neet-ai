"""Plan end dates (add_plan_expires_at_and_plan_events.sql): user_plan.plan_expires_at + the
plan_events audit table, the admin endpoints that set/extend/clear an end date, and the
student-facing GET /plan/status. Offline-mock shape like test_plan_cache.py/
test_chat_plan_lookup_dedup.py: Supabase is a small duck-typed fake assigned directly to
server.async_client, Redis is the same small in-process fake test_plan_cache.py uses -- nothing
here ever reaches a real Supabase project or a real Redis.

Checks:
1. get_user_plan / _resolve_plan_expiry: an end date in the past -> "free" (stored `plan` column
   itself is never touched); an end date in the future -> the real plan, unaffected; no end date
   at all -> the real plan, unaffected (every paid account before this column existed).
2. Redis TTL is capped at the seconds remaining until plan_expires_at when that's sooner than
   PLAN_CACHE_TTL_SECONDS, and is exactly PLAN_CACHE_TTL_SECONDS (never more) when there's no end
   date or it's already in the past.
3. plan_expires_at missing from the schema (production before the migration runs): get_user_plan,
   _fetch_plan_row and the admin endpoints all fall back to the pre-migration, plan-only shape --
   never crash, never return something other than the real stored plan.
4. plan_events missing from the schema: writing a plan change still succeeds; only the audit row
   itself silently fails to write.
5. _plan_end_of_day_ist / _plan_last_active_date_ist round-trip, and the exact IST midnight
   boundary: an end date today only lapses at the NEXT IST midnight, not sooner.
6. POST /admin/plan/set: resolves a UUID identifier directly and an email via the admin users
   filter lookup; duration_days vs custom_end_date validation; "free" clears any end date;
   invalidates the Redis cache and writes a plan_events row every time. A resolved end date
   already in the past is refused with a 400 by default (plan_end_date_in_past) -- nothing
   written -- unless allow_past=true is given, the explicit override for correcting history or
   deliberately ending a plan early. duration_days can never itself resolve to the past.
6b. POST /admin/plan/test-expiry (staging-only): sets an exact ISO 8601 plan_expires_at for
   testing expiry in minutes, something the real day-granularity tools can't do. Refuses
   outright (403) on production via _is_production_deploy(), writes a plan_events row with
   changed_by="staging-test-hook", and invalidates every plan cache the same way a real admin
   change does.
7. POST /admin/plan/extend: adds to the CURRENT end date when still active, or counts from today
   when there's no end date or it's already expired.
8. POST /admin/set-user-plan (legacy): behaves exactly as before (plan only, end date untouched)
   but now also writes a plan_events row.
9. GET /plan/status: shape for an active plan with an end date, no end date, a plan that lapsed
   within the last 7 days (ended_recently), one that lapsed longer ago (plain "free", no ended_*
   fields), and no Bearer token at all (401).
10. The contractor key is checked against none of the new endpoints -- every one 401s for it,
    exactly like any other admin-only route that isn't verify_admin_or_contractor_pdf.
11. The Planner's own short-lived plan cache (_todo_user_plan/_todo_plan_cache) is clamped to
    seconds-until-expiry the same way get_user_plan's own Redis cache is (item 2 above) -- a
    plan lapsing in, say, 10 seconds doesn't keep unlocking Planner for the full 60s TTL.

Run with: python test_plan_expiry.py
"""
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


UID_A = "aaaaaaaa-0000-4000-8000-00000000000a"
UID_B = "bbbbbbbb-0000-4000-8000-00000000000b"
TOKENS = {"token-a": UID_A, "token-b": UID_B}
AUTH_A = {"Authorization": "Bearer token-a"}
ADMIN_KEY = "test-admin-plan-expiry-key"
CONTRACTOR_KEY = "test-contractor-plan-expiry-key"


# ---------------- Fake Redis: same three ops test_plan_cache.py's fake provides ----------------

class FakeRedis:
    def __init__(self):
        self.store = {}
        self.last_ex = None

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None, **kw):
        self.last_ex = ex
        self.store[key] = value
        return True

    async def delete(self, key):
        existed = key in self.store
        self.store.pop(key, None)
        return 1 if existed else 0


class FakeResp:
    def __init__(self, status_code=200, data=None, headers=None):
        self.status_code = status_code
        self._data = data if data is not None else []
        self.headers = headers or {}
        self.text = "" if status_code < 400 else json.dumps({"message": "boom"})

    def json(self):
        return self._data


def _table(url):
    return str(url).split("/rest/v1/")[-1].split("?")[0]


def _params_items(params):
    """server.py passes either a dict or a list of (key, value) tuples (for repeated keys like
    two plan_expires_at filters) -- this fake needs to read both shapes the same way."""
    if params is None:
        return []
    if isinstance(params, dict):
        return list(params.items())
    return list(params)


def _params_all(params, key):
    return [v for k, v in _params_items(params) if k == key]


def _params_one(params, key, default=""):
    vals = _params_all(params, key)
    return vals[0] if vals else default


class FakeSupabase:
    """user_plan_rows: user_id -> {"plan", "plan_expires_at", "first_paid_at"}.
    auth_users: user_id -> email, for the admin users `filter` lookup.
    plan_expires_at_supported / plan_events_supported: False simulates an unmigrated database --
    see _note_plan_expires_column_missing and _write_plan_event's own fallback handling."""

    def __init__(self, user_plan_rows=None, auth_users=None,
                 plan_expires_at_supported=True, plan_events_supported=True):
        self.user_plan_rows = {k: dict(v) for k, v in (user_plan_rows or {}).items()}
        self.auth_users = dict(auth_users or {})
        self.plan_expires_at_supported = plan_expires_at_supported
        self.plan_events_supported = plan_events_supported
        self.plan_events = []
        self.user_plan_get_calls = 0
        self.user_plan_writes = []

    async def get(self, url, headers=None, params=None, **kw):
        url_s = str(url)
        if url_s.endswith("/auth/v1/user"):
            authz = (headers or {}).get("Authorization", "")
            uid = TOKENS.get(authz[7:]) if authz.lower().startswith("bearer ") else None
            return FakeResp(200, {"id": uid, "email": "x@example.com"}) if uid else FakeResp(401, {})
        if url_s.endswith("/auth/v1/admin/users"):
            filt = _params_one(params, "filter", "").lower()
            users = [{"id": uid, "email": email} for uid, email in self.auth_users.items()
                     if filt and filt in email.lower()]
            return FakeResp(200, {"users": users})
        table = _table(url_s)
        select = _params_one(params, "select", "")
        if table == "user_plan":
            if "plan_expires_at" in select and not self.plan_expires_at_supported:
                return FakeResp(400, {"message": "column user_plan.plan_expires_at does not exist"})
            # The two admin list endpoints filter without user_id (gte/lte on plan_expires_at,
            # plan in.(pro,max)) -- real row-level filtering so those endpoints are genuinely
            # exercised, not just smoke-tested.
            uid_filter = _params_one(params, "user_id", "")
            self.user_plan_get_calls += 1 if uid_filter else 0
            rows = []
            for uid, row in self.user_plan_rows.items():
                if uid_filter and uid_filter.split("eq.")[-1] != uid:
                    continue
                plan_filter = _params_one(params, "plan", "")
                if plan_filter.startswith("in.(") and row.get("plan") not in plan_filter[4:-1].split(","):
                    continue
                expires_raw = row.get("plan_expires_at")
                ok = True
                for cond in _params_all(params, "plan_expires_at"):
                    op, _, val = cond.partition(".")
                    if op == "is" and val == "null":
                        ok = ok and not expires_raw
                        continue
                    if not expires_raw:
                        ok = False
                        break
                    ev, cv = datetime.fromisoformat(expires_raw), datetime.fromisoformat(val)
                    if op == "gte": ok = ok and ev >= cv
                    elif op == "lte": ok = ok and ev <= cv
                    elif op == "lt": ok = ok and ev < cv
                    elif op == "gt": ok = ok and ev > cv
                if not ok:
                    continue
                out = {"user_id": uid, "plan": row.get("plan", "free")}
                if "plan_expires_at" in select or select == "*":
                    out["plan_expires_at"] = row.get("plan_expires_at")
                if "first_paid_at" in select:
                    out["first_paid_at"] = row.get("first_paid_at")
                rows.append(out)
            limit = _params_one(params, "limit", "")
            if str(limit).isdigit():
                rows = rows[: int(limit)]
            return FakeResp(200, rows, headers={"content-range": f"0-0/{len(rows)}"})
        if table == "plan_events":
            if not self.plan_events_supported:
                return FakeResp(400, {"message": "relation \"public.plan_events\" does not exist"})
            uid_filter = _params_one(params, "user_id", "")
            events = [e for e in self.plan_events if not uid_filter or e["user_id"] == uid_filter.split("eq.")[-1]]
            events = sorted(events, key=lambda e: e["changed_at"], reverse=True)
            return FakeResp(200, events)
        if table == "referrals":
            return FakeResp(200, [])
        return FakeResp(200, [])

    async def post(self, url, headers=None, json=None, params=None, **kw):
        table = _table(str(url))
        if table == "user_plan":
            self.user_plan_writes.append(dict(json))
            uid = json["user_id"]
            row = dict(self.user_plan_rows.get(uid, {}))
            row["plan"] = json["plan"]
            if "plan_expires_at" in json:
                row["plan_expires_at"] = json["plan_expires_at"]
            if "first_paid_at" in json:
                row["first_paid_at"] = json["first_paid_at"]
            self.user_plan_rows[uid] = row
            return FakeResp(200, [row])
        if table == "plan_events":
            if not self.plan_events_supported:
                return FakeResp(400, {"message": "relation \"public.plan_events\" does not exist"})
            event = dict(json)
            event.setdefault("changed_at", datetime.now(timezone.utc).isoformat())
            self.plan_events.append(event)
            return FakeResp(201, [event])
        return FakeResp(201, [])

    async def patch(self, url, headers=None, params=None, json=None, **kw):
        return FakeResp(200, [], headers={"content-range": "*/0"})

    async def delete(self, url, headers=None, params=None, **kw):
        return FakeResp(200, [], headers={"content-range": "*/1"})

    async def request(self, method, url, headers=None, json=None, **kw):
        return FakeResp(200, [])


def reset_state():
    server.redis_client = None
    server._redis_consecutive_failures = 0
    server._redis_breaker_open_until = 0.0
    server._plan_cache_hits = 0
    server._plan_cache_misses = 0
    server._plan_cache_invalidations = 0
    server._todo_plan_cache.clear()
    server._plan_expires_column_missing_logged = False
    server.ADMIN_PASSWORD = ADMIN_KEY
    server.CONTRACTOR_PDF_KEY = CONTRACTOR_KEY
    server._admin_login_attempts.clear()  # a wrong-key check in one test must never lock out the next


def make(user_plan_rows=None, auth_users=None, plan_expires_at_supported=True,
         plan_events_supported=True, with_redis=True):
    reset_state()
    fs = FakeSupabase(user_plan_rows=user_plan_rows, auth_users=auth_users,
                       plan_expires_at_supported=plan_expires_at_supported,
                       plan_events_supported=plan_events_supported)
    server.async_client = fs
    fr = None
    if with_redis:
        fr = FakeRedis()
        server.redis_client = fr
    return fs, fr


def iso(dt):
    return dt.isoformat()


@pytest.fixture
def env():
    before = len(_failed)
    fs, fr = make()
    yield fs, fr
    reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 1. effective plan from plan + plan_expires_at ----------------

def test_expired_plan_acts_as_free(env):
    print("\n# [1a] an end date in the past -> effective plan is free, stored plan untouched")
    fs, fr = env
    past = iso(datetime.now(timezone.utc) - timedelta(days=1))
    fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": past}
    plan = asyncio.run(server.get_user_plan(UID_A))
    check("effective plan is free", plan == "free", plan)
    check("stored plan column was never written to", fs.user_plan_writes == [], fs.user_plan_writes)


def test_active_plan_keeps_pro(env):
    print("\n# [1b] an end date in the future -> the real plan, unaffected")
    fs, fr = env
    future = iso(datetime.now(timezone.utc) + timedelta(days=10))
    fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": future}
    plan = asyncio.run(server.get_user_plan(UID_A))
    check("still pro", plan == "pro", plan)


def test_empty_end_date_unchanged(env):
    print("\n# [1c] no end date at all -> the real plan, exactly as every account before this column existed")
    fs, fr = env
    fs.user_plan_rows[UID_A] = {"plan": "max", "plan_expires_at": None}
    plan = asyncio.run(server.get_user_plan(UID_A))
    check("still max", plan == "max", plan)


# ---------------- 2. Redis TTL capped by expiry ----------------

def test_cache_ttl_capped_by_expiry(env):
    print("\n# [2a] TTL is capped at the seconds remaining until plan_expires_at when sooner than the default")
    fs, fr = env
    soon = datetime.now(timezone.utc) + timedelta(seconds=30)
    fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(soon)}
    asyncio.run(server.get_user_plan(UID_A))
    check("ttl is capped near 30s, never the full default", fr.last_ex is not None and fr.last_ex <= 30, fr.last_ex)
    check("ttl is strictly less than the default", fr.last_ex < server.PLAN_CACHE_TTL_SECONDS, fr.last_ex)


def test_cache_ttl_default_when_no_expiry_or_already_past(env):
    print("\n# [2b] ttl is exactly the default when there's no end date, or it's already in the past")
    fs, fr = env
    fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": None}
    asyncio.run(server.get_user_plan(UID_A))
    check("no end date -> default ttl", fr.last_ex == server.PLAN_CACHE_TTL_SECONDS, fr.last_ex)

    fr.store.clear()
    fs.user_plan_rows[UID_B] = {"plan": "pro", "plan_expires_at": iso(datetime.now(timezone.utc) - timedelta(days=1))}
    asyncio.run(server.get_user_plan(UID_B))
    check("already expired -> default ttl (nothing left to clamp against)", fr.last_ex == server.PLAN_CACHE_TTL_SECONDS, fr.last_ex)


def test_todo_plan_cache_clamped_to_expiry(env):
    print("\n# [11] the Planner's own plan cache TTL is clamped to seconds-until-expiry, same as get_user_plan's own cache")
    fs, fr = env
    soon = datetime.now(timezone.utc) + timedelta(seconds=10)
    fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(soon)}
    before_call = time.monotonic()
    plan = asyncio.run(server._todo_user_plan(UID_A))
    check("returns the real (still-active) plan", plan == "pro", plan)
    remaining = server._todo_plan_cache[UID_A][1] - before_call
    check("cached TTL is clamped near 10s, nowhere near the default 60s", 0 < remaining <= 10.5, remaining)

    # No end date at all -> still the full default 60s TTL, unaffected by the clamp.
    fr.store.clear()
    server._todo_plan_cache.clear()
    fs.user_plan_rows[UID_B] = {"plan": "pro", "plan_expires_at": None}
    before_call2 = time.monotonic()
    asyncio.run(server._todo_user_plan(UID_B))
    remaining2 = server._todo_plan_cache[UID_B][1] - before_call2
    check("no end date -> the full default 60s TTL, unclamped", 59 <= remaining2 <= 60.5, remaining2)

    # A cache hit (second call, still within the clamped TTL) never re-fetches the row.
    hits_before = fs.user_plan_get_calls
    asyncio.run(server._todo_user_plan(UID_B))
    check("a cache hit costs zero extra user_plan reads", fs.user_plan_get_calls == hits_before, (fs.user_plan_get_calls, hits_before))


# ---------------- 3/4. missing column / missing table never crash ----------------

def test_missing_plan_expires_column_falls_back_safely():
    print("\n# [3] plan_expires_at missing entirely: get_user_plan falls back to the plan-only read")
    before = len(_failed)
    fs, fr = make(plan_expires_at_supported=False)
    try:
        fs.user_plan_rows[UID_A] = {"plan": "pro"}
        plan = asyncio.run(server.get_user_plan(UID_A))
        check("still returns the real stored plan, never crashes", plan == "pro", plan)
        check("logged exactly once (flag flipped)", server._plan_expires_column_missing_logged is True)

        row = asyncio.run(server._fetch_plan_row(UID_A))
        check("_fetch_plan_row degrades to plan-only too", row.get("plan") == "pro" and row.get("plan_expires_at") is None, row)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_set_plan_survives_missing_column_and_table():
    print("\n# [3b/4] /admin/plan/set still succeeds when both plan_expires_at and plan_events are missing")
    before = len(_failed)
    fs, fr = make(plan_expires_at_supported=False, plan_events_supported=False)
    try:
        fs.user_plan_rows[UID_A] = {"plan": "free"}
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "pro", "duration_days": 30},
                    headers={"X-Admin-Key": ADMIN_KEY})
        check("plan change itself never fails because of the missing columns/table", r.status_code == 200 and r.json().get("success") is True, r.text)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_plan_events_write_failure_does_not_block_plan_change():
    print("\n# [4b] plan_events missing: the plan change succeeds, only the audit row silently fails")
    before = len(_failed)
    fs, fr = make(plan_events_supported=False)
    try:
        fs.user_plan_rows[UID_A] = {"plan": "free"}
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "pro", "duration_days": 30},
                    headers={"X-Admin-Key": ADMIN_KEY})
        check("plan change succeeds", r.status_code == 200 and r.json().get("success") is True, r.text)
        check("plan was actually updated", fs.user_plan_rows[UID_A]["plan"] == "pro", fs.user_plan_rows[UID_A])
        check("no event row exists (table missing)", fs.plan_events == [], fs.plan_events)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 5. IST end-of-day boundary ----------------

def test_ist_end_of_day_round_trip():
    print("\n# [5a] _plan_end_of_day_ist / _plan_last_active_date_ist round-trip")
    from datetime import date
    d = date(2027, 1, 28)
    expires_at = server._plan_end_of_day_ist(d)
    check("lapses at the following midnight IST", expires_at == datetime(2027, 1, 29, 0, 0, tzinfo=server.IST), expires_at)
    check("last active date round-trips back to the same day", server._plan_last_active_date_ist(expires_at) == d, server._plan_last_active_date_ist(expires_at))


def test_ist_boundary_full_last_day_kept(env):
    print("\n# [5b] a plan ending today keeps the FULL day -- only lapses at the next IST midnight, not before")
    fs, fr = env
    from datetime import date
    today_ist = datetime.now(timezone.utc).astimezone(server.IST).date()
    expires_at = server._plan_end_of_day_ist(today_ist)
    fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(expires_at)}
    plan = asyncio.run(server.get_user_plan(UID_A))
    now_ist = datetime.now(timezone.utc).astimezone(server.IST)
    if now_ist.date() == today_ist:
        check("still pro -- today hasn't lapsed yet", plan == "pro", plan)
    else:
        check("ran across real IST midnight mid-test (flaky window, not a real failure)", True)


# ---------------- 6. POST /admin/plan/set ----------------

def test_admin_plan_set_by_uuid_and_duration():
    print("\n# [6a] identifier as a UUID is used directly; duration_days counts today as day 1")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "free"}
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "pro", "duration_days": 30, "note": "test"},
                    headers={"X-Admin-Key": ADMIN_KEY})
        check("succeeds", r.status_code == 200 and r.json().get("success") is True, r.text)
        row = fs.user_plan_rows[UID_A]
        check("plan set to pro", row["plan"] == "pro", row)
        today_ist = datetime.now(timezone.utc).astimezone(server.IST).date()
        expected = server._plan_end_of_day_ist(today_ist + timedelta(days=29))
        check("end date is today + 29 days (30 days inclusive of today)", row["plan_expires_at"] == iso(expected), row["plan_expires_at"])
        check("cache invalidated", server._PLAN_CACHE_KEY_PREFIX + UID_A not in fr.store, fr.store)
        check("one plan_events row written", len(fs.plan_events) == 1 and fs.plan_events[0]["action"] == "set", fs.plan_events)
        check("event carries the note", fs.plan_events[0]["note"] == "test", fs.plan_events[0])
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_set_by_email():
    print("\n# [6b] identifier as an email resolves via the admin users filter lookup")
    before = len(_failed)
    fs, fr = make(auth_users={UID_B: "student@example.com"})
    try:
        fs.user_plan_rows[UID_B] = {"plan": "free"}
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": "Student@Example.com", "plan": "max", "duration_days": 30},
                    headers={"X-Admin-Key": ADMIN_KEY})
        check("succeeds, resolved case-insensitively", r.status_code == 200 and r.json().get("success") is True, r.text)
        check("the right user's row was changed", fs.user_plan_rows[UID_B]["plan"] == "max", fs.user_plan_rows)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_set_unknown_email_404():
    print("\n# [6c] an email matching nobody -> 404, no row touched")
    before = len(_failed)
    fs, fr = make(auth_users={UID_B: "someone@example.com"})
    try:
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": "nobody@example.com", "plan": "pro", "duration_days": 30},
                    headers={"X-Admin-Key": ADMIN_KEY})
        check("404", r.status_code == 404, r.text)
        check("nothing written", fs.user_plan_writes == [], fs.user_plan_writes)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_set_requires_exactly_one_of_duration_or_custom_date():
    print("\n# [6d] a paid plan needs exactly one of duration_days / custom_end_date")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "free"}
        tc = TestClient(server.app)
        r_neither = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "pro"}, headers={"X-Admin-Key": ADMIN_KEY})
        check("neither given -> 400", r_neither.status_code == 400, r_neither.text)
        r_both = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "pro", "duration_days": 30, "custom_end_date": "2027-01-28"}, headers={"X-Admin-Key": ADMIN_KEY})
        check("both given -> 400", r_both.status_code == 400, r_both.text)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_set_free_clears_expiry():
    print("\n# [6e] setting free clears any existing end date")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(datetime.now(timezone.utc) + timedelta(days=10))}
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "free"}, headers={"X-Admin-Key": ADMIN_KEY})
        check("succeeds", r.status_code == 200 and r.json().get("success") is True, r.text)
        row = fs.user_plan_rows[UID_A]
        check("plan is free", row["plan"] == "free", row)
        check("end date cleared", row["plan_expires_at"] is None, row)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_set_custom_date_in_past_is_rejected_by_default():
    print("\n# [6f] a custom end date in the past is refused by default -- 400, nothing changed")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(datetime.now(timezone.utc) + timedelta(days=30))}
        yesterday = (datetime.now(timezone.utc).astimezone(server.IST).date() - timedelta(days=1)).isoformat()
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "pro", "custom_end_date": yesterday}, headers={"X-Admin-Key": ADMIN_KEY})
        check("400, not a silent success", r.status_code == 400, r.status_code)
        check("a structured, recognizable error code", r.json().get("detail", {}).get("code") == "plan_end_date_in_past", r.text)
        plan = asyncio.run(server.get_user_plan(UID_A))
        check("the existing (still-active) plan was never touched", plan == "pro", plan)
        check("no plan_events row was written for the refused attempt", fs.plan_events == [], fs.plan_events)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_set_custom_date_in_past_allowed_with_allow_past():
    print("\n# [6g] allow_past=true is the explicit override -- same past date now succeeds")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(datetime.now(timezone.utc) + timedelta(days=30))}
        yesterday = (datetime.now(timezone.utc).astimezone(server.IST).date() - timedelta(days=1)).isoformat()
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "pro", "custom_end_date": yesterday, "allow_past": True}, headers={"X-Admin-Key": ADMIN_KEY})
        check("succeeds", r.status_code == 200 and r.json().get("success") is True, r.text)
        plan = asyncio.run(server.get_user_plan(UID_A))
        check("effective plan is now free (already lapsed)", plan == "free", plan)
        check("a plan_events row was written for the deliberate override", len(fs.plan_events) == 1 and fs.plan_events[0]["action"] == "set", fs.plan_events)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_set_duration_days_can_never_resolve_to_the_past():
    print("\n# [6h] duration_days always resolves to end-of-today or later -- the past-date check never fires for it")
    before = len(_failed)
    fs, fr = make()
    try:
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/set", json={"identifier": UID_A, "plan": "pro", "duration_days": 1}, headers={"X-Admin-Key": ADMIN_KEY})
        check("duration_days=1 still succeeds (never rejected as 'past')", r.status_code == 200 and r.json().get("success") is True, r.text)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 7. POST /admin/plan/extend ----------------

def test_admin_plan_extend_adds_to_current_end_date_when_active():
    print("\n# [7a] extend adds to the CURRENT end date, not from today, when still active")
    before = len(_failed)
    fs, fr = make()
    try:
        current_end = server._plan_end_of_day_ist(datetime.now(timezone.utc).astimezone(server.IST).date() + timedelta(days=5))
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(current_end)}
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/extend", json={"identifier": UID_A, "days": 30}, headers={"X-Admin-Key": ADMIN_KEY})
        check("succeeds", r.status_code == 200 and r.json().get("success") is True, r.text)
        row = fs.user_plan_rows[UID_A]
        check("plan tier unchanged", row["plan"] == "pro", row)
        check("new end date is old + 30 days exactly", row["plan_expires_at"] == iso(current_end + timedelta(days=30)), row["plan_expires_at"])
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_extend_counts_from_today_when_expired():
    print("\n# [7b] extend counts from today when there's no end date, or it's already expired")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(datetime.now(timezone.utc) - timedelta(days=2))}
        tc = TestClient(server.app)
        r = tc.post("/admin/plan/extend", json={"identifier": UID_A, "days": 30}, headers={"X-Admin-Key": ADMIN_KEY})
        check("succeeds", r.status_code == 200 and r.json().get("success") is True, r.text)
        today_ist = datetime.now(timezone.utc).astimezone(server.IST).date()
        expected = server._plan_end_of_day_ist(today_ist + timedelta(days=29))
        check("new end date counts 30 days from today, not from the old lapsed date", fs.user_plan_rows[UID_A]["plan_expires_at"] == iso(expected), fs.user_plan_rows[UID_A]["plan_expires_at"])
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 8. legacy /admin/set-user-plan unchanged + now logs an event ----------------

def test_legacy_set_user_plan_unchanged_and_logs_event():
    print("\n# [8] /admin/set-user-plan keeps its old behavior (end date untouched) and now writes plan_events")
    before = len(_failed)
    fs, fr = make()
    try:
        future = iso(datetime.now(timezone.utc) + timedelta(days=15))
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": future}
        tc = TestClient(server.app)
        r = tc.post("/admin/set-user-plan", json={"user_id": UID_A, "plan": "max"}, headers={"X-Admin-Key": ADMIN_KEY})
        check("succeeds", r.status_code == 200 and r.json().get("success") is True, r.text)
        row = fs.user_plan_rows[UID_A]
        check("plan changed", row["plan"] == "max", row)
        check("existing end date left untouched", row["plan_expires_at"] == future, row["plan_expires_at"])
        check("cache invalidated", server._PLAN_CACHE_KEY_PREFIX + UID_A not in fr.store, fr.store)
        check("one plan_events row written for the legacy endpoint too", len(fs.plan_events) == 1 and fs.plan_events[0]["action"] == "legacy_set_plan", fs.plan_events)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 8b. POST /admin/plan/test-expiry (staging-only) ----------------

def _set_deploy_env(name):
    # On staging, _is_production_deploy() reads APP_ENV directly (the same check
    # _StagingRobotsMiddleware already uses), not _SENTRY_ENVIRONMENT.
    saved = server.APP_ENV
    server.APP_ENV = name
    return saved


def test_plan_test_expiry_refused_on_production():
    print("\n# [8b-1] the staging-only test hook refuses outright on production (403), nothing changed")
    before = len(_failed)
    fs, fr = make()
    saved_env = _set_deploy_env("production")
    try:
        fs.user_plan_rows[UID_A] = {"plan": "free"}
        tc = TestClient(server.app)
        soon = iso(datetime.now(timezone.utc) + timedelta(minutes=2))
        r = tc.post("/admin/plan/test-expiry", json={"identifier": UID_A, "plan": "pro", "plan_expires_at": soon}, headers={"X-Admin-Key": ADMIN_KEY})
        check("403 on production", r.status_code == 403, r.status_code)
        check("nothing was written", fs.user_plan_rows[UID_A]["plan"] == "free" and not fs.plan_events, (fs.user_plan_rows[UID_A], fs.plan_events))
    finally:
        server.APP_ENV = saved_env
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_plan_test_expiry_works_on_staging():
    print("\n# [8b-2] on staging, sets an exact timestamp, writes plan_events with changed_by='staging-test-hook', invalidates caches")
    before = len(_failed)
    fs, fr = make()
    saved_env = _set_deploy_env("staging")
    try:
        fs.user_plan_rows[UID_A] = {"plan": "free"}
        # Warm both caches so the test can prove they're actually cleared, not just that the
        # write succeeded.
        asyncio.run(server.get_user_plan(UID_A))
        asyncio.run(server._todo_user_plan(UID_A))
        tc = TestClient(server.app)
        soon = datetime.now(timezone.utc) + timedelta(minutes=2)
        r = tc.post("/admin/plan/test-expiry", json={"identifier": UID_A, "plan": "pro", "plan_expires_at": iso(soon), "note": "manual QA"}, headers={"X-Admin-Key": ADMIN_KEY})
        check("succeeds", r.status_code == 200 and r.json().get("success") is True, r.text)
        row = fs.user_plan_rows[UID_A]
        check("plan set to pro", row["plan"] == "pro", row)
        check("the exact timestamp given was stored, not rounded to end-of-day", row["plan_expires_at"] == iso(soon), (row["plan_expires_at"], iso(soon)))
        check("plan_events row has changed_by='staging-test-hook'", len(fs.plan_events) == 1 and fs.plan_events[0]["changed_by"] == "staging-test-hook", fs.plan_events)
        check("plan_events note carried through", fs.plan_events[0]["note"] == "manual QA", fs.plan_events)
        check("main plan cache invalidated", server._PLAN_CACHE_KEY_PREFIX + UID_A not in fr.store, fr.store)
        check("Planner's own cache invalidated too", UID_A not in server._todo_plan_cache, server._todo_plan_cache)
        plan = asyncio.run(server.get_user_plan(UID_A))
        check("a fresh read sees the real new plan, not a stale cached one", plan == "pro", plan)
    finally:
        server.APP_ENV = saved_env
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_plan_test_expiry_validation():
    print("\n# [8b-3] plan must be pro/max, unknown identifier -> 404, a bad timestamp -> 400")
    before = len(_failed)
    fs, fr = make()
    saved_env = _set_deploy_env("staging")
    try:
        fs.user_plan_rows[UID_A] = {"plan": "free"}
        tc = TestClient(server.app)
        soon = iso(datetime.now(timezone.utc) + timedelta(minutes=2))
        r = tc.post("/admin/plan/test-expiry", json={"identifier": UID_A, "plan": "free", "plan_expires_at": soon}, headers={"X-Admin-Key": ADMIN_KEY})
        check("plan='free' rejected (nothing to test expiry on)", r.status_code == 400, r.status_code)
        r = tc.post("/admin/plan/test-expiry", json={"identifier": "nobody@example.com", "plan": "pro", "plan_expires_at": soon}, headers={"X-Admin-Key": ADMIN_KEY})
        check("unknown identifier -> 404", r.status_code == 404, r.status_code)
        r = tc.post("/admin/plan/test-expiry", json={"identifier": UID_A, "plan": "pro", "plan_expires_at": "not-a-timestamp"}, headers={"X-Admin-Key": ADMIN_KEY})
        check("unparseable plan_expires_at -> 400", r.status_code == 400, r.status_code)
        check("nothing was written by any of the rejected attempts", fs.user_plan_rows[UID_A]["plan"] == "free" and not fs.plan_events, (fs.user_plan_rows[UID_A], fs.plan_events))
    finally:
        server.APP_ENV = saved_env
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 9. GET /plan/status ----------------

def test_plan_status_active_with_end_date():
    print("\n# [9a] active plan with an end date: plan, expires_at, expires_on, days_left all set")
    before = len(_failed)
    fs, fr = make()
    try:
        end_date = datetime.now(timezone.utc).astimezone(server.IST).date() + timedelta(days=5)
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(server._plan_end_of_day_ist(end_date))}
        tc = TestClient(server.app)
        r = tc.get("/plan/status", headers=AUTH_A)
        check("200", r.status_code == 200, r.text)
        data = r.json()
        check("plan is pro", data["plan"] == "pro", data)
        check("expires_on is the end date", data["expires_on"] == end_date.isoformat(), data)
        check("days_left is 5", data["days_left"] == 5, data)
        check("ended_recently is false", data["ended_recently"] is False, data)
        check("ended_plan/ended_on are null", data["ended_plan"] is None and data["ended_on"] is None, data)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_plan_status_no_end_date():
    print("\n# [9b] paid plan with no end date: plan is set, nothing else is")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "max", "plan_expires_at": None}
        tc = TestClient(server.app)
        data = tc.get("/plan/status", headers=AUTH_A).json()
        check("plan is max", data["plan"] == "max", data)
        check("expires_at/expires_on/days_left all null", data["expires_at"] is None and data["expires_on"] is None and data["days_left"] is None, data)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_plan_status_ended_recently():
    print("\n# [9c] lapsed within the last 7 days: plan is free, ended_recently carries the old plan + date")
    before = len(_failed)
    fs, fr = make()
    try:
        end_date = datetime.now(timezone.utc).astimezone(server.IST).date() - timedelta(days=2)
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(server._plan_end_of_day_ist(end_date))}
        tc = TestClient(server.app)
        data = tc.get("/plan/status", headers=AUTH_A).json()
        check("effective plan is free", data["plan"] == "free", data)
        check("ended_recently is true", data["ended_recently"] is True, data)
        check("ended_plan is the old plan", data["ended_plan"] == "pro", data)
        check("ended_on is the last active date", data["ended_on"] == end_date.isoformat(), data)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_plan_status_ended_long_ago_no_ended_fields():
    print("\n# [9d] lapsed more than 7 days ago: plain free, no ended_* fields at all")
    before = len(_failed)
    fs, fr = make()
    try:
        end_date = datetime.now(timezone.utc).astimezone(server.IST).date() - timedelta(days=30)
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(server._plan_end_of_day_ist(end_date))}
        tc = TestClient(server.app)
        data = tc.get("/plan/status", headers=AUTH_A).json()
        check("effective plan is free", data["plan"] == "free", data)
        check("ended_recently is false", data["ended_recently"] is False, data)
        check("ended_plan/ended_on both null", data["ended_plan"] is None and data["ended_on"] is None, data)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_plan_status_requires_auth():
    print("\n# [9e] no Bearer token -> 401, no Supabase call needed to know that")
    before = len(_failed)
    fs, fr = make()
    try:
        tc = TestClient(server.app)
        r = tc.get("/plan/status")
        check("401", r.status_code == 401, r.text)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_plan_status_reads_through_its_own_cache():
    print("\n# [9f] GET /plan/status is cached (its own key, separate from get_user_plan's) -- a repeat")
    print("# call within the TTL hits zero new DB calls, and an admin plan change invalidates it")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(datetime.now(timezone.utc) + timedelta(days=10))}
        tc = TestClient(server.app)
        r1 = tc.get("/plan/status", headers=AUTH_A)
        check("first call succeeds", r1.status_code == 200 and r1.json()["plan"] == "pro", r1.text)
        calls_after_first = fs.user_plan_get_calls
        check("exactly one DB call on the first (uncached) call", calls_after_first == 1, calls_after_first)

        r2 = tc.get("/plan/status", headers=AUTH_A)
        check("second call still correct", r2.status_code == 200 and r2.json()["plan"] == "pro", r2.text)
        check("no new DB call -- served from its own cache", fs.user_plan_get_calls == calls_after_first, fs.user_plan_get_calls)

        days_left_before = r1.json()["days_left"]
        tc.post("/admin/plan/extend", json={"identifier": UID_A, "days": 30}, headers={"X-Admin-Key": ADMIN_KEY})
        calls_before_third = fs.user_plan_get_calls  # the extend call itself makes its own (uncached) reads
        r3 = tc.get("/plan/status", headers=AUTH_A)
        check("after an admin change, the cache was invalidated -- a fresh DB call is made", fs.user_plan_get_calls == calls_before_third + 1, fs.user_plan_get_calls)
        check("and reflects the change -- 30 more days than before", r3.json()["days_left"] == days_left_before + 30, (r3.json()["days_left"], days_left_before))
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


# ---------------- 10. contractor key never passes any new admin endpoint ----------------

def test_contractor_key_401s_on_every_new_admin_endpoint():
    print("\n# [10] the contractor key is a 401 on every new /admin/plan/* endpoint, same as any other admin-only route")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "free"}
        tc = TestClient(server.app)
        contractor_headers = {"X-Admin-Key": CONTRACTOR_KEY}
        calls = [
            ("POST", "/admin/plan/set", {"identifier": UID_A, "plan": "pro", "duration_days": 30}),
            ("POST", "/admin/plan/extend", {"identifier": UID_A, "days": 30}),
            ("POST", "/admin/plan/test-expiry", {"identifier": UID_A, "plan": "pro", "plan_expires_at": iso(datetime.now(timezone.utc) + timedelta(minutes=2))}),
            ("GET", "/admin/plan/ending-soon", None),
            ("GET", "/admin/plan/ended-recently", None),
            ("GET", "/admin/plan/no-expiry-count", None),
            ("GET", f"/admin/plan/lookup?identifier={UID_A}", None),
            ("POST", "/admin/set-user-plan", {"user_id": UID_A, "plan": "pro"}),
        ]
        for method, path, body in calls:
            server._admin_login_attempts.clear()  # each call is its own check, not a brute-force attempt to rate-limit
            r = tc.post(path, json=body, headers=contractor_headers) if method == "POST" else tc.get(path, headers=contractor_headers)
            check(f"{method} {path} -> 401 for the contractor key", r.status_code == 401, r.text)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


def test_admin_plan_list_and_count_endpoints_smoke():
    print("\n# bonus: the three list/count endpoints return the right shape and real filtering")
    before = len(_failed)
    fs, fr = make()
    try:
        fs.user_plan_rows[UID_A] = {"plan": "pro", "plan_expires_at": iso(datetime.now(timezone.utc) + timedelta(days=3))}
        fs.user_plan_rows[UID_B] = {"plan": "max", "plan_expires_at": None}
        tc = TestClient(server.app)
        headers = {"X-Admin-Key": ADMIN_KEY}

        r1 = tc.get("/admin/plan/ending-soon", headers=headers)
        check("ending-soon 200 with rows", r1.status_code == 200 and "rows" in r1.json(), r1.text)
        check("ending-soon includes A, excludes B (no end date)", {row["user_id"] for row in r1.json()["rows"]} == {UID_A}, r1.json())

        r2 = tc.get("/admin/plan/ended-recently", headers=headers)
        check("ended-recently 200 with rows, empty here", r2.status_code == 200 and r2.json()["rows"] == [], r2.text)

        r3 = tc.get("/admin/plan/no-expiry-count", headers=headers)
        check("no-expiry-count is 1 (only B)", r3.status_code == 200 and r3.json()["count"] == 1, r3.text)

        r4 = tc.get(f"/admin/plan/lookup?identifier={UID_A}", headers=headers)
        check("lookup 200 with the right shape", r4.status_code == 200 and r4.json()["plan"] == "pro" and "events" in r4.json(), r4.text)
    finally:
        reset_state()
    assert_no_new_check_failures(_failed, before)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")

    test_expired_plan_acts_as_free(make())
    test_active_plan_keeps_pro(make())
    test_empty_end_date_unchanged(make())
    test_cache_ttl_capped_by_expiry(make())
    test_cache_ttl_default_when_no_expiry_or_already_past(make())
    test_todo_plan_cache_clamped_to_expiry(make())
    test_missing_plan_expires_column_falls_back_safely()
    test_admin_set_plan_survives_missing_column_and_table()
    test_plan_events_write_failure_does_not_block_plan_change()
    test_ist_end_of_day_round_trip()
    test_ist_boundary_full_last_day_kept(make())
    test_admin_plan_set_by_uuid_and_duration()
    test_admin_plan_set_by_email()
    test_admin_plan_set_unknown_email_404()
    test_admin_plan_set_requires_exactly_one_of_duration_or_custom_date()
    test_admin_plan_set_free_clears_expiry()
    test_admin_plan_set_custom_date_in_past_is_rejected_by_default()
    test_admin_plan_set_custom_date_in_past_allowed_with_allow_past()
    test_admin_plan_set_duration_days_can_never_resolve_to_the_past()
    test_admin_plan_extend_adds_to_current_end_date_when_active()
    test_admin_plan_extend_counts_from_today_when_expired()
    test_legacy_set_user_plan_unchanged_and_logs_event()
    test_plan_test_expiry_refused_on_production()
    test_plan_test_expiry_works_on_staging()
    test_plan_test_expiry_validation()
    test_plan_status_active_with_end_date()
    test_plan_status_no_end_date()
    test_plan_status_ended_recently()
    test_plan_status_ended_long_ago_no_ended_fields()
    test_plan_status_requires_auth()
    test_plan_status_reads_through_its_own_cache()
    test_contractor_key_401s_on_every_new_admin_endpoint()
    test_admin_plan_list_and_count_endpoints_smoke()
    reset_state()

    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
