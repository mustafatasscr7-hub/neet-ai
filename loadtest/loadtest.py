#!/usr/bin/env python3
"""Load-test driver for the NEET AI STAGING backend only.

Not imported by server.py or any other app code -- this is a standalone operator tool. See
README.md for setup, environment variables, how to run a ramp plan, and how to read a report.

Every run refuses to proceed unless its target is exactly the staging backend host and that
host's own /health/ready reports it is running in fake-AI mode -- see validate_target() and
preflight_check() below. This is the only thing standing between this script and a real bill on
a real provider, so neither check is relaxed by any command-line flag.
"""
import argparse
import asyncio
import hashlib
import json
import os
import random
import re
import signal
import string
import sys
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / ".loadtest_users.json"
RESULTS_DIR = HERE / "results"

# The one allowed target -- see docs/staging.md / the staging Railway service. No flag can
# widen this: --target is still passed through validate_target() below.
ALLOWED_TARGET_HOST = "neet-ai-staging-production.up.railway.app"
DEFAULT_TARGET = f"https://{ALLOWED_TARGET_HOST}"

# The staging Supabase project's own ref (from its URL, https://<ref>.supabase.co). setup/
# cleanup refuse to run against anything else, no matter what STAGING_SUPABASE_URL says.
STAGING_SUPABASE_PROJECT_REF = "hyejyrvxkbvjecfapryj"

_PRODUCTION_LOOKALIKE_HINTS = ("api.neet-ai.com", "neet-ai-production", "neet-ai.com")

# Generic NEET-style questions across Physics/Chemistry/Biology, written for this script --
# no book or question-bank text. Fake-AI mode never actually reads these (it ignores the
# question and streams synthetic filler), so their content only needs to look plausible in
# logs/traces, not be accurate.
#
# Reworded from an earlier version of this list specifically so every one of these is new text
# server.py's embedding_cache has never seen before: a prior run (under the old, pre-fix
# FAKE_EMBEDDINGS, which handed back a meaningless random vector for every question regardless
# of content) would have permanently cached that meaningless vector under the OLD wording's own
# question_hash, and that stale cache entry would keep returning the old, un-anchored vector for
# this wording too -- masking the fix this run is specifically meant to exercise. New wording
# sidesteps that without needing to touch the staging DB at all.
QUESTIONS = [
    "Explain how osmosis differs from diffusion.",
    "Apply Newton's second law to a block sliding down a frictionless incline.",
    "Walk through the main steps of photosynthesis.",
    "Contrast mitosis with meiosis.",
    "Describe how to balance a redox reaction.",
    "Define the SI unit of electric resistance.",
    "State Mendel's law of segregation, with an example.",
    "Contrast an exothermic reaction with an endothermic one.",
    "Describe how the human heart pumps blood through the body.",
    "Find the equivalent resistance of three resistors connected in series.",
    "Describe the structure and function of a neuron.",
    "Contrast kinetic energy with potential energy.",
    "Explain how natural selection drives evolution over time.",
    "State the ideal gas equation and explain each term in it.",
    "Contrast a covalent bond with an ionic bond.",
    "Describe what happens during the light and dark reactions of photosynthesis.",
    "Explain how the pH of a solution is calculated from its hydrogen ion concentration.",
    "State the law of conservation of momentum.",
    "Describe the structure of DNA and its role in heredity.",
    "Contrast an artery with a vein.",
]

# Deliberately NOT NEET-related -- every one of these contains a term from server.py's own
# OFF_TOPIC_PYQ_TERMS denylist (_is_off_topic_pyq_query), which FAKE_EMBEDDINGS now reads to
# decide which of its two synthetic-vector modes a question gets (see _fake_deterministic_vector
# on server.py). These exercise the "genuinely off-topic" mode: the off-topic skip-gate should
# fire on the very first attempt, one ncert_search call, same as a real off-topic chit-chat
# doubt -- never the expensive multi-variant merge fallback.
OFFTOPIC_QUESTIONS = [
    "Who won the last cricket world cup?",
    "What's the capital of Australia?",
    "Can you recommend a good Bollywood movie?",
    "How do I change a flat tire on my car?",
    "Who is the current prime minister of India?",
    "What's a good recipe for a birthday cake?",
    "Which football club won the most recent Olympics gold?",
    "Who is your favourite actor or actress?",
]

# ---------------------------------------------------------------- seed-ncert
#
# Staging's own ncert_content table starts empty, so server.py's FAKE_EMBEDDINGS on-topic path
# (_fake_reference_embedding) has no real row to anchor an on-topic query's embedding to, and
# falls back to plain noise -- which matches nothing, so every on-topic question was taking NCERT
# retrieval's expensive multi-variant merge-fallback path (see _match_with_merge_fallback on
# server.py), not the cheap single-match path real traffic actually hits. These rows give it
# something real to match: every one of them is marked (chapter_name starting with "LOADTEST", an
# existing text column -- no schema change) so `cleanup` can find and remove exactly them.
#
# Dummy content only -- no NCERT or textbook text. 2 subjects x 4 chapters, language left at the
# table's own default ('en'): the loadtest tool only ever sends English question text, so there's
# nothing here for the Hindi (embedding_gemini) anchor to match against regardless.
NCERT_LOADTEST_CHAPTERS = [
    ("Physics", 11, "LOADTEST Physics Chapter 1"),
    ("Physics", 11, "LOADTEST Physics Chapter 2"),
    ("Physics", 12, "LOADTEST Physics Chapter 3"),
    ("Physics", 12, "LOADTEST Physics Chapter 4"),
    ("Biology", 11, "LOADTEST Biology Chapter 1"),
    ("Biology", 11, "LOADTEST Biology Chapter 2"),
    ("Biology", 12, "LOADTEST Biology Chapter 3"),
    ("Biology", 12, "LOADTEST Biology Chapter 4"),
]
NCERT_LOADTEST_MARKER_PATTERN = "LOADTEST*"  # PostgREST `like` wildcard -- matches any chapter_name starting with LOADTEST
NCERT_EMBEDDING_DIMS = 1536  # ncert_content.embedding is vector(1536) -- see supabase/staging_schema.sql
NCERT_CLEANUP_MAX_ROWS = 50


def _loadtest_embedding_vector(dims: int = NCERT_EMBEDDING_DIMS) -> list:
    """One fixed vector, seeded off a constant string so it's identical on every run -- given to
    EVERY seeded LOADTEST row's `embedding` column, deliberately all the same value.

    _fake_reference_embedding (server.py) hands every on-topic FAKE_EMBEDDINGS query back
    whichever LOADTEST row's embedding it happens to read first for ('embedding', 'en') -- since
    every row here shares this one vector, it doesn't matter which row that is: the query's own
    embedding comes back bit-for-bit identical to it. match_ncert's cosine similarity between an
    embedding and itself is always 1.0, so every LOADTEST row clears NCERT_MATCH_THRESHOLD_EN
    (0.5) on the very first attempt -- one ncert_search call, no merge-fallback retry, same shape
    as a genuine on-topic doubt's normal case."""
    return list(random.Random("neet-ai-loadtest-ncert-anchor-v1").uniform(-1.0, 1.0) for _ in range(dims))


def _loadtest_ncert_rows() -> list:
    embedding = _loadtest_embedding_vector()
    return [
        {
            "subject": subject,
            "class": class_num,
            "chapter_name": chapter_name,
            "content": (
                f"Loadtest placeholder text {i} for {chapter_name}. This is synthetic filler "
                "text, written for the staging load test only and never generated from, or "
                "based on, any real NCERT or textbook content. It exists purely so retrieval "
                "has something real to match during testing and must never be shown to an "
                "actual student."
            ),
            "language": "en",
            "embedding": embedding,
        }
        for i, (subject, class_num, chapter_name) in enumerate(NCERT_LOADTEST_CHAPTERS, start=1)
    ]


async def _fetch_loadtest_ncert_rows(client: httpx.AsyncClient, supabase_url: str, headers: dict) -> list:
    resp = await client.get(
        f"{supabase_url}/rest/v1/ncert_content", headers=headers,
        params={"select": "id,chapter_name", "chapter_name": f"like.{NCERT_LOADTEST_MARKER_PATTERN}"},
    )
    return resp.json() if resp.status_code == 200 else []


# ---------------------------------------------------------------- stale embedding_cache purge
#
# get_embedding() on server.py checks embedding_cache BEFORE ever calling FAKE_EMBEDDINGS'
# _fake_deterministic_vector -- so a question this tool already asked while ncert_content was
# still empty (its on-topic path falling back to noise, same as off-topic) has that noise vector
# cached under its own question_hash forever, keyed on the question text alone, with no awareness
# that the table it was computed against has since changed. Reseeding ncert_content does nothing
# for that cached question: the stale noise comes back from the cache every time, masking the
# whole reason seed-ncert exists. Confirmed live 2026-12-28: every one of this tool's own 28
# QUESTIONS/OFFTOPIC_QUESTIONS entries already had a cache row from an earlier run.
#
# _normalize_for_cache_key/_question_hash below duplicate server.py's normalize_for_cache_key +
# get_embedding's own hashing exactly (not imported from server.py, which pulls in this repo's
# whole app and its heavy dependencies -- this tool's own requirements.txt stays httpx +
# python-dotenv only). test_fake_ai_mode.py cross-checks this copy against the real
# server.normalize_for_cache_key so the two can't silently drift apart.
def _normalize_for_cache_key(text: str) -> str:
    normalized = unicodedata.normalize("NFC", text)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    normalized = re.sub(r"[\s.?!]+$", "", normalized)
    return normalized


def _question_hash(text: str) -> str:
    return hashlib.sha256(_normalize_for_cache_key(text).encode()).hexdigest()


def _loadtest_question_hashes() -> list:
    """Every embedding_cache question_hash this tool's own QUESTIONS/OFFTOPIC_QUESTIONS pool
    could ever produce -- the exact, bounded set purged below, never a blanket delete."""
    return sorted({_question_hash(q) for q in QUESTIONS + OFFTOPIC_QUESTIONS})


async def _purge_loadtest_embedding_cache(client: httpx.AsyncClient, supabase_url: str, headers: dict):
    hashes = _loadtest_question_hashes()
    resp = await client.delete(f"{supabase_url}/rest/v1/embedding_cache", headers=headers,
                                params={"question_hash": f"in.({','.join(hashes)})"})
    if resp.status_code not in (200, 204):
        print(f"  warning: could not purge stale embedding_cache rows (status {resp.status_code})", file=sys.stderr)


async def cmd_seed_ncert(_args):
    supabase_url = require_staging_supabase_url()
    service_key = require_env("STAGING_SUPABASE_SERVICE_KEY")
    headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}", "Content-Type": "application/json"}

    async with httpx.AsyncClient(timeout=30) as client:
        existing = await _fetch_loadtest_ncert_rows(client, supabase_url, headers)
        if existing:
            fail(f"{len(existing)} LOADTEST ncert_content row(s) already exist -- run `cleanup` first")

        rows = _loadtest_ncert_rows()
        resp = await client.post(f"{supabase_url}/rest/v1/ncert_content", headers=headers, json=rows)
        if resp.status_code not in (200, 201):
            fail(f"could not insert LOADTEST ncert_content rows (status {resp.status_code}): {resp.text[:300]}")

        await _purge_loadtest_embedding_cache(client, supabase_url, headers)

    subjects = sorted({r["subject"] for r in rows})
    chapters = sorted({r["chapter_name"] for r in rows})
    print(f"Seeded {len(rows)} LOADTEST ncert_content row(s) -- subjects: {', '.join(subjects)}; "
          f"{len(chapters)} chapters. All rows share one identical embedding by design "
          f"(see _loadtest_embedding_vector) so every on-topic loadtest question matches on the "
          f"very first ncert_search call. Also purged any stale embedding_cache row for this "
          f"tool's own QUESTIONS/OFFTOPIC_QUESTIONS pool (see _purge_loadtest_embedding_cache).")


def fail(message: str):
    print(f"REFUSED: {message}", file=sys.stderr)
    raise SystemExit(1)


def require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        fail(f"{name} is not set")
    return value


def require_staging_supabase_url() -> str:
    url = os.environ.get("STAGING_SUPABASE_URL", "")
    if not url or STAGING_SUPABASE_PROJECT_REF not in url:
        fail(
            f"STAGING_SUPABASE_URL does not look like the staging project "
            f"({STAGING_SUPABASE_PROJECT_REF}) -- refusing to touch it"
        )
    return url.rstrip("/")


def validate_target(url: str) -> str:
    """The only safety gate that matters more than this one: a non-staging host never gets a
    single request from this script, no matter which command or flag was used to reach here."""
    url = (url or "").rstrip("/")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or host != ALLOWED_TARGET_HOST:
        hint = " -- this looks like a production address" if any(h in url for h in _PRODUCTION_LOOKALIKE_HINTS) else ""
        fail(f"target must be exactly {DEFAULT_TARGET} -- got {url!r}{hint}")
    return url


async def preflight_check(client: httpx.AsyncClient, target: str):
    """Refuses to proceed unless the target's own /health/ready confirms it is staging AND
    running in fake-AI mode. This is what actually stops a real bill, not the host check alone
    -- the host could be right and FAKE_AI_MODE could still be off on that deploy."""
    try:
        resp = await client.get(f"{target}/health/ready", timeout=10)
        body = resp.json()
    except Exception as e:
        fail(f"could not reach or parse {target}/health/ready: {e}")
    if body.get("env") != "staging":
        fail(f"/health/ready reports env={body.get('env')!r}, not 'staging' -- refusing to load-test this target")
    if body.get("fake_ai") is not True:
        fail(
            "/health/ready reports fake_ai is not true -- set FAKE_AI_MODE=true (and APP_ENV=staging) "
            "on the staging Railway service before running this script"
        )
    print(f"Preflight OK: {target} -- env=staging fake_ai=true fake_embeddings={body.get('fake_embeddings')}")


# ---------------------------------------------------------------- setup / cleanup

def _random_password() -> str:
    return "Lt-" + "".join(random.choices(string.ascii_letters + string.digits, k=24))


_LOADTEST_EMAIL_RE = re.compile(r"^loadtest\+(\d+)@example\.invalid$")


def _next_loadtest_email_index(users: list) -> int:
    """One past the highest loadtest+N@example.invalid index already in `users` -- so a
    setup --append run never reuses, and can never collide with, an existing account's email."""
    indices = [int(m.group(1)) for u in users for m in [_LOADTEST_EMAIL_RE.match(u.get("email", ""))] if m]
    return max(indices) + 1 if indices else 0


async def _raise_users_to_pro(client: httpx.AsyncClient, target: str, admin_password: str, users: list):
    for u in users:
        try:
            await client.post(f"{target}/admin/set-user-plan", headers={"X-Admin-Key": admin_password},
                               json={"user_id": u["id"], "plan": "pro"})
        except Exception as e:
            print(f"  warning: could not raise plan for {u['id']}: {e}", file=sys.stderr)


async def cmd_setup(args):
    supabase_url = require_staging_supabase_url()
    service_key = require_env("STAGING_SUPABASE_SERVICE_KEY")
    admin_password = os.environ.get("STAGING_ADMIN_PASSWORD", "")
    target = validate_target(args.target)

    existing_users = []
    start_index = 0
    if STATE_FILE.exists():
        if not args.append:
            fail(f"{STATE_FILE.name} already exists -- run `cleanup` first, pass --append to add "
                 f"{args.count} more accounts on top of the existing ones, or remove the file if "
                 f"you know it's stale")
        existing_users = json.loads(STATE_FILE.read_text())
        start_index = _next_loadtest_email_index(existing_users)
    elif args.append:
        fail(f"--append given but {STATE_FILE.name} does not exist -- run setup without --append first")

    headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}", "Content-Type": "application/json"}
    # Only the auth-user creation (an admin/service-role action, not subject to the password-grant
    # rate limit below) happens in this loop -- sign-in is deferred to _refresh_user_tokens just
    # below, which already signs a whole list of accounts in ONE AT A TIME (never concurrently)
    # and retries any 429 in backed-off rounds. Reusing it here (instead of an inline sign-in
    # right after each creation, as this used to do) means a fresh batch gets the exact same
    # rate-limit handling refresh-tokens already relies on, instead of a second, untested copy of
    # it -- and a user whose sign-in never succeeds is simply never added to `new_users` below,
    # rather than silently creating an orphaned auth user with no corresponding account entry.
    new_users = []
    async with httpx.AsyncClient(timeout=30) as client:
        await preflight_check(client, target)
        for i in range(args.count):
            idx = start_index + i
            email = f"loadtest+{idx}@example.invalid"
            password = _random_password()
            resp = await client.post(
                f"{supabase_url}/auth/v1/admin/users", headers=headers,
                json={"email": email, "password": password, "email_confirm": True},
            )
            if resp.status_code not in (200, 201):
                print(f"  user {idx}: FAILED to create (status {resp.status_code})", file=sys.stderr)
                continue
            user_id = resp.json()["id"]
            new_users.append({"id": user_id, "email": email, "password": password,
                               "device_id": str(uuid.uuid4())})
            if (i + 1) % 25 == 0 or i + 1 == args.count:
                print(f"  created {i + 1}/{args.count}")

        print(f"  signing in {len(new_users)} new account(s) (one at a time, backing off on Supabase's own rate limit)...")
        refreshed, failed_ids = await _refresh_user_tokens(new_users, supabase_url, service_key)
        failed_ids = set(failed_ids)
        if failed_ids:
            print(f"  {len(failed_ids)} new account(s) never signed in -- dropped, not saved", file=sys.stderr)
        new_users = [u for u in new_users if u["id"] not in failed_ids]

        if admin_password:
            await _raise_users_to_pro(client, target, admin_password, new_users)

    users = existing_users + new_users
    STATE_FILE.write_text(json.dumps(users, indent=2))
    try:
        os.chmod(STATE_FILE, 0o600)
    except OSError:
        pass  # best-effort on platforms without POSIX permission bits (e.g. Windows)
    plan_note = "raised to 'pro' (950,000 tokens/day)" if admin_password else \
        "left at the default plan -- set STAGING_ADMIN_PASSWORD to raise it so accounts don't hit the free daily cap mid-run"
    verb = "Added" if args.append else "Created"
    print(f"\n{verb} {len(new_users)}/{args.count} test accounts (total now {len(users)}), plan {plan_note}.")
    print(f"Saved to {STATE_FILE} -- keep this file out of git (it holds real session tokens).")


async def _cleanup_loadtest_ncert_rows(client: httpx.AsyncClient, supabase_url: str, headers: dict, dry_run: bool):
    rows = await _fetch_loadtest_ncert_rows(client, supabase_url, headers)
    if not rows:
        print("No LOADTEST ncert_content rows to delete.")
        return
    if dry_run:
        print(f"Would delete {len(rows)} LOADTEST ncert_content row(s) (dry run -- nothing deleted).")
        return
    if len(rows) > NCERT_CLEANUP_MAX_ROWS:
        fail(f"refusing to delete {len(rows)} ncert_content rows matching the LOADTEST marker -- "
             f"over the {NCERT_CLEANUP_MAX_ROWS}-row safety cap. Check for a marker collision with "
             f"real content before retrying.")
    resp = await client.delete(f"{supabase_url}/rest/v1/ncert_content", headers=headers,
                                params={"chapter_name": f"like.{NCERT_LOADTEST_MARKER_PATTERN}"})
    if resp.status_code in (200, 204):
        print(f"Deleted {len(rows)} LOADTEST ncert_content row(s).")
    else:
        print(f"  warning: could not delete LOADTEST ncert_content rows (status {resp.status_code})", file=sys.stderr)


async def cmd_cleanup(args):
    supabase_url = require_staging_supabase_url()
    service_key = require_env("STAGING_SUPABASE_SERVICE_KEY")
    headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}"}
    dry_run = getattr(args, "dry_run", False)

    async with httpx.AsyncClient(timeout=30) as client:
        await _cleanup_loadtest_ncert_rows(client, supabase_url, headers, dry_run)

        if not STATE_FILE.exists():
            print("No test accounts to clean up -- no state file.")
            return
        users = json.loads(STATE_FILE.read_text())
        if dry_run:
            print(f"Would delete {len(users)} test account(s) and their rows (dry run -- nothing deleted).")
            return

        deleted = 0
        for u in users:
            uid = u["id"]
            # Rows this load test itself can create for the account (see README's "What this
            # touches" section) -- deleted before the auth user itself, in case the project's
            # own foreign keys aren't set to cascade.
            for table in ("active_sessions", "usage_log", "provider_usage_log"):
                try:
                    await client.delete(f"{supabase_url}/rest/v1/{table}", headers=headers,
                                         params={"user_id": f"eq.{uid}"})
                except Exception as e:
                    print(f"  warning: could not clear {table} for {uid}: {e}", file=sys.stderr)
            try:
                resp = await client.delete(f"{supabase_url}/auth/v1/admin/users/{uid}", headers=headers)
                if resp.status_code in (200, 204):
                    deleted += 1
                else:
                    print(f"  warning: could not delete auth user {uid} (status {resp.status_code})", file=sys.stderr)
            except Exception as e:
                print(f"  warning: could not delete auth user {uid}: {e}", file=sys.stderr)
    STATE_FILE.unlink()
    print(f"Deleted {deleted}/{len(users)} test accounts and their rows. {STATE_FILE.name} removed.")


# ---------------------------------------------------------------- token refresh (re-sign-in only)

def _save_users(users):
    STATE_FILE.write_text(json.dumps(users, indent=2))
    try:
        os.chmod(STATE_FILE, 0o600)
    except OSError:
        pass  # best-effort on platforms without POSIX permission bits (e.g. Windows)


async def _refresh_user_tokens(users, supabase_url, service_key, max_rounds=10,
                                initial_cooldown_seconds=15.0, cooldown_backoff=2.0,
                                max_cooldown_seconds=90.0, pace_seconds=0.5):
    """Re-signs in every account already in `users` with its own stored password -- never
    creates an account. Mutates each dict's `token`/`signed_in_at` in place (so callers holding
    a `pool` built from the same list of dicts, e.g. via select_pool, see the new token too).

    Supabase's own auth token endpoint rate-limits password grants per project (observed: a
    burst of ~12-20 succeed, the rest come back 429 over_request_rate_limit, refilling over
    roughly a minute) -- signing in 50+ accounts back-to-back trips it. Only a 429 is retried,
    in rounds with a cooldown between them; any other failure (e.g. the account no longer
    exists) is left alone rather than burning a round on something a wait won't fix.

    Two changes from an earlier, more impatient version of this function, after a live run
    against the full 100-account pool showed it giving up too early -- most of the pool was
    still pending after its fixed 6 rounds of a flat 12s cooldown each:
    - Paced one sign-in at a time WITHIN a round too (`pace_seconds` between each), not just
      between rounds -- firing all 100 sign-ins back-to-back is itself most of what trips the
      limit in the first place; spreading them out gives the bucket a real chance to refill
      mid-round instead of guaranteeing a wall of 429s.
    - The cooldown between rounds now grows (`cooldown_backoff` per round, capped at
      `max_cooldown_seconds`) instead of staying fixed -- closer to the ~60s the bucket actually
      needs to meaningfully refill (see the comment above); a short fixed wait kept retrying into
      a bucket that hadn't refilled yet. Combined with more rounds, a run starting with the full
      pool rate-limited now has real patience to work through several refill cycles instead of
      giving up after one or two."""
    headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}", "Content-Type": "application/json"}
    refreshed = 0
    other_failed = []
    pending = list(users)
    cooldown = initial_cooldown_seconds
    async with httpx.AsyncClient(timeout=30) as client:
        for round_num in range(max_rounds):
            if not pending:
                break
            still_pending = []
            for i, u in enumerate(pending):
                try:
                    login = await client.post(
                        f"{supabase_url}/auth/v1/token?grant_type=password", headers=headers,
                        json={"email": u["email"], "password": u["password"]},
                    )
                except Exception:
                    still_pending.append(u)
                    continue
                if login.status_code == 200:
                    u["token"] = login.json()["access_token"]
                    u["signed_in_at"] = datetime.now(timezone.utc).isoformat()
                    refreshed += 1
                elif login.status_code == 429:
                    still_pending.append(u)
                else:
                    other_failed.append(u["id"])
                if i < len(pending) - 1:
                    await asyncio.sleep(pace_seconds)
            pending = still_pending
            if pending and round_num < max_rounds - 1:
                print(f"    {len(pending)} sign-in(s) rate-limited by Supabase -- waiting {cooldown:.0f}s "
                      f"before retrying (round {round_num + 2}/{max_rounds})...")
                await asyncio.sleep(cooldown)
                cooldown = min(cooldown * cooldown_backoff, max_cooldown_seconds)
    failed = other_failed + [u["id"] for u in pending]
    return refreshed, failed


async def cmd_refresh_tokens(_args):
    supabase_url = require_staging_supabase_url()
    service_key = require_env("STAGING_SUPABASE_SERVICE_KEY")
    if not STATE_FILE.exists():
        fail(f"no {STATE_FILE.name} -- run `setup --count N` first")
    users = json.loads(STATE_FILE.read_text())
    if not users:
        fail("state file has no users -- setup failed earlier?")
    refreshed, failed = await _refresh_user_tokens(users, supabase_url, service_key)
    _save_users(users)
    print(f"Refreshed {refreshed}/{len(users)} sign-in tokens (accounts unchanged, no new accounts created).")
    if failed:
        print(f"  {len(failed)} account(s) failed to sign in again -- check they still exist on staging.",
              file=sys.stderr)


def _oldest_token_age_seconds(users, now=None):
    """Age, in seconds, of the stalest `signed_in_at` in `users`. A user with no `signed_in_at`
    at all (state file from before this field existed) counts as infinitely old, so it forces a
    refresh rather than silently running on a token of unknown age."""
    now = now or datetime.now(timezone.utc)
    ages = []
    for u in users:
        ts = u.get("signed_in_at")
        if not ts:
            return float("inf")
        try:
            ages.append((now - datetime.fromisoformat(ts)).total_seconds())
        except ValueError:
            return float("inf")
    return max(ages) if ages else 0.0


async def _ensure_fresh_tokens(users, supabase_url, service_key, max_age_seconds):
    age = _oldest_token_age_seconds(users)
    if age <= max_age_seconds:
        return
    print(f"  Sign-in tokens are {age / 60:.0f} min old (over the {max_age_seconds / 60:.0f} min limit) -- "
          f"refreshing before this stage...")
    refreshed, failed = await _refresh_user_tokens(users, supabase_url, service_key)
    _save_users(users)
    print(f"  Refreshed {refreshed}/{len(users)} tokens.")
    if failed:
        print(f"  warning: {len(failed)} account(s) failed to refresh", file=sys.stderr)


# ---------------------------------------------------------------- pro-plan check (before a stage starts)

def _non_pro_fraction(pool, plan_by_id):
    """Pure helper over an already-fetched id->plan map, split out from _check_pro_plan so the
    percentage math is testable without a network call."""
    if not pool:
        return 0.0, 0, 0
    non_pro = [u for u in pool if plan_by_id.get(u["id"]) != "pro"]
    return 100.0 * len(non_pro) / len(pool), len(non_pro), len(pool)


async def _check_pro_plan(pool, supabase_url, service_key):
    ids = list({u["id"] for u in pool})
    headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}"}
    plan_by_id = {}
    async with httpx.AsyncClient(timeout=30) as client:
        for i in range(0, len(ids), 200):
            batch = ids[i:i + 200]
            try:
                resp = await client.get(
                    f"{supabase_url}/rest/v1/user_plan", headers=headers,
                    params={"user_id": f"in.({','.join(batch)})", "select": "user_id,plan"},
                )
                if resp.status_code == 200:
                    for row in resp.json():
                        plan_by_id[row["user_id"]] = row["plan"]
            except Exception:
                pass  # a row missing from plan_by_id is treated as non-pro below, which is the safe direction
    return _non_pro_fraction(pool, plan_by_id)


def select_pool(users, concurrency):
    pool = users[:concurrency]
    if len(pool) < concurrency:
        print(f"  warning: only {len(pool)} test accounts for a {concurrency}-student stage -- "
              f"reusing accounts (run `setup --count {concurrency}` for one account per student)", file=sys.stderr)
        pool = [users[i % len(users)] for i in range(concurrency)]
    return pool


# ---------------------------------------------------------------- run: metrics

def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(values) - 1)
    if f == c:
        return values[f]
    return values[f] + (values[c] - values[f]) * (k - f)


class StageMetrics:
    def __init__(self):
        self.requests = 0
        self.errors_by_status = {}
        self.exceptions = 0
        self.rate_limited = 0
        self.dropped = 0
        self.ttft = []
        self.total_time = []
        self.stopped_reason = None  # set by _stage_watchdog if a stop rule trips mid-stage

    def record_success(self, ttft: float, total: float):
        self.requests += 1
        self.ttft.append(ttft)
        self.total_time.append(total)

    def record_status(self, status: int):
        self.requests += 1
        self.errors_by_status[status] = self.errors_by_status.get(status, 0) + 1
        if status == 429:
            self.rate_limited += 1

    def record_dropped(self):
        self.requests += 1
        self.exceptions += 1
        self.dropped += 1

    def bad_count(self) -> int:
        """Non-200 responses plus dropped/failed streams -- the numerator for the live error-rate
        stop rule (_watchdog_should_stop_for_errors); 429s are included here on purpose (a
        rate-limited student is still a failed request from the student's point of view)."""
        return sum(self.errors_by_status.values()) + self.dropped


class RunState:
    """Shared across every stage: a global cap on total /chat requests, and the Ctrl+C kill
    switch. Both are checked at the one point per loop iteration that starts an actual /chat
    call -- heartbeat and /chats/sync are cheap and already bounded by their own per-account
    rate limits, so they're not counted against the cap."""
    def __init__(self, max_requests: int):
        self.max_requests = max_requests
        self.total_requests = 0
        self.stop = False

    def allow_request(self) -> bool:
        if self.stop:
            return False
        if self.max_requests and self.total_requests >= self.max_requests:
            return False
        self.total_requests += 1
        return True


# ---------------------------------------------------------------- run: one virtual student

def pick_question(off_topic_ratio: float) -> str:
    pool = OFFTOPIC_QUESTIONS if random.random() < off_topic_ratio else QUESTIONS
    return random.choice(pool)


def build_question_text(question: str, unique: bool) -> str:
    """Appends a short random, content-free suffix so every request's own question text is
    unique -- see --unique-questions (default on). Without this, this tool's fixed 28-question
    pool (QUESTIONS + OFFTOPIC_QUESTIONS) reused across every student/stage would make both of
    server.py's own per-question-text Redis caches (get_embedding's embedding_cache, and
    _diagram_exists_for's own diagram-exists cache -- both keyed on the SHA-256 of the normalized
    question text) hit far more often than real student traffic ever would: real students rarely
    type the exact identical question text twice, let alone dozens of different students sharing
    one of only 28 strings. With this on, every request's text is new, so neither cache can ever
    hit in this mode -- see the README's own note on reading a report run this way.

    The suffix is a short hex token only -- no real words -- appended AFTER the question's own
    text and punctuation, so it can never match (or accidentally defeat) server.py's off-topic
    keyword classifier (_is_off_topic_pyq_query), which only looks for whole-word matches from
    OFF_TOPIC_PYQ_TERMS; every one of those words in the original question stays intact."""
    if not unique:
        return question
    return f"{question} ({uuid.uuid4().hex[:10]})"


async def student_loop(client, user, target, stage_deadline, state, metrics, think_min, think_max,
                        loadtest_key, burst_event, off_topic_ratio=0.15, unique_questions=True):
    headers = {
        "Authorization": f"Bearer {user['token']}",
        "X-Device-Id": user["device_id"],
        "X-Loadtest-Key": loadtest_key,
        "Content-Type": "application/json",
    }
    is_first_heartbeat = True
    while not state.stop and time.monotonic() < stage_deadline:
        try:
            await client.post(
                f"{target}/session/heartbeat", headers=headers, timeout=10,
                json={"user_id": user["id"], "device_id": user["device_id"],
                      "device_label": "loadtest", "is_login": is_first_heartbeat},
            )
        except Exception:
            pass
        is_first_heartbeat = False

        if burst_event is not None:
            # Burst students line up here and are released together (see run_stage) so their
            # /chat calls land in the same second, instead of each starting on its own schedule.
            await burst_event.wait()

        if not state.allow_request():
            break
        question = build_question_text(pick_question(off_topic_ratio), unique_questions)
        start = time.monotonic()
        first_byte_at = None
        status = None
        dropped = False
        try:
            async with client.stream(
                "POST", f"{target}/chat", headers=headers, timeout=90,
                # skip_cache: True -- otherwise many students asking the same built-in question
                # would hit the shared answer cache instead of actually exercising generation.
                json={"text": question, "skip_cache": True},
            ) as resp:
                status = resp.status_code
                async for chunk in resp.aiter_text():
                    if chunk and first_byte_at is None:
                        first_byte_at = time.monotonic()
        except Exception:
            dropped = True
        total = time.monotonic() - start

        if dropped:
            metrics.record_dropped()
        elif status != 200:
            metrics.record_status(status)
        else:
            metrics.record_success((first_byte_at or time.monotonic()) - start, total)

        try:
            await client.get(f"{target}/chats/sync", headers=headers, timeout=10)
        except Exception:
            pass

        remaining = stage_deadline - time.monotonic()
        if remaining <= 0 or state.stop:
            break
        await asyncio.sleep(max(0.0, min(random.uniform(think_min, think_max), remaining)))


# ---------------------------------------------------------------- run: live stop rules
#
# The loadtest tool otherwise only reports a summary once a stage's full duration has elapsed --
# with no live circuit breaker, a stage against a genuinely broken backend would keep hammering it
# (and burning through real think-time/request budget) for the rest of its configured minutes
# instead of stopping as soon as that's obviously pointless. Both decisions below are pure
# (no sleeping, no network) so they're unit-testable without real timing; _stage_watchdog is the
# thin async wrapper that calls them on a timer and flips the same `state.stop` Ctrl+C uses.

def _watchdog_should_stop_for_errors(total_requests: int, bad_requests: int, threshold: float, min_requests: int) -> bool:
    """threshold is a fraction (0.05 == 5%). Never trips before `min_requests` requests have
    completed -- a 1/3 failure rate in the stage's first few seconds is noise, not a signal."""
    if total_requests < min_requests:
        return False
    return (bad_requests / total_requests) > threshold


def _watchdog_should_stop_for_health(health_fail_since, now: float, fail_seconds: float) -> bool:
    """health_fail_since is the monotonic() time /health/ready first started failing, or None
    while it's healthy -- the caller owns resetting it to None on any successful check."""
    return health_fail_since is not None and (now - health_fail_since) >= fail_seconds


async def _stage_watchdog(client: httpx.AsyncClient, target: str, state: "RunState", metrics: StageMetrics,
                           stage_deadline: float, interval: float = 5.0, health_fail_seconds: float = 30.0,
                           error_rate_threshold: float = 0.05, min_requests_for_error_check: int = 20):
    """Polls /health/ready every `interval` seconds for the rest of the stage, and sets
    state.stop (the same flag Ctrl+C sets, already checked by every student_loop iteration) the
    moment either stop rule trips: /health/ready failing for `health_fail_seconds` straight, or
    the stage's own live error rate (StageMetrics.bad_count() / requests so far) going over
    `error_rate_threshold` once at least `min_requests_for_error_check` requests have completed.
    Sets metrics.stopped_reason so the report can say WHY a stage ended early instead of looking
    like it simply ran its full duration."""
    health_fail_since = None
    while not state.stop and time.monotonic() < stage_deadline:
        await asyncio.sleep(min(interval, max(0.0, stage_deadline - time.monotonic())))
        if state.stop or time.monotonic() >= stage_deadline:
            break
        now = time.monotonic()
        try:
            resp = await client.get(f"{target}/health/ready", timeout=10)
            healthy = resp.status_code == 200
        except Exception:
            healthy = False
        health_fail_since = None if healthy else (health_fail_since or now)
        if _watchdog_should_stop_for_health(health_fail_since, now, health_fail_seconds):
            metrics.stopped_reason = f"/health/ready failed for over {health_fail_seconds:.0f}s"
            print(f"\nSTOPPING STAGE: {metrics.stopped_reason}.", file=sys.stderr)
            state.stop = True
            return
        if _watchdog_should_stop_for_errors(metrics.requests, metrics.bad_count(), error_rate_threshold, min_requests_for_error_check):
            rate = metrics.bad_count() / metrics.requests
            metrics.stopped_reason = f"error rate {rate:.1%} ({metrics.bad_count()}/{metrics.requests}) over the {error_rate_threshold:.0%} threshold"
            print(f"\nSTOPPING STAGE: {metrics.stopped_reason}.", file=sys.stderr)
            state.stop = True
            return


async def run_stage(client, pool, target, duration, state, think_min, think_max,
                     burst_pct, stagger_seconds, loadtest_key, off_topic_ratio=0.15,
                     watchdog: bool = True, error_rate_threshold: float = 0.05, unique_questions: bool = True):
    metrics = StageMetrics()
    stage_deadline = time.monotonic() + duration
    concurrency = len(pool)

    burst_count = round(concurrency * burst_pct / 100)
    burst_indices = set(random.sample(range(concurrency), burst_count)) if burst_count else set()
    burst_event = asyncio.Event() if burst_count else None

    async def release_burst():
        await asyncio.sleep(min(3.0, duration / 4 if duration else 3.0))
        if burst_event is not None:
            burst_event.set()

    async def one_student(i, user):
        if i not in burst_indices and stagger_seconds > 0:
            jitter = random.uniform(0, stagger_seconds)
            await asyncio.sleep(max(0.0, min(jitter, stage_deadline - time.monotonic())))
        await student_loop(client, user, target, stage_deadline, state, metrics, think_min, think_max,
                            loadtest_key, burst_event if i in burst_indices else None, off_topic_ratio, unique_questions)

    tasks = [asyncio.create_task(one_student(i, user)) for i, user in enumerate(pool)]
    release_task = asyncio.create_task(release_burst()) if burst_count else None
    watchdog_task = asyncio.create_task(
        _stage_watchdog(client, target, state, metrics, stage_deadline, error_rate_threshold=error_rate_threshold)
    ) if watchdog else None
    await asyncio.gather(*tasks, return_exceptions=True)
    if release_task:
        release_task.cancel()
    if watchdog_task:
        watchdog_task.cancel()
    return metrics


def print_stage_summary(concurrency, metrics, duration):
    achieved_rps = metrics.requests / duration if duration else 0.0
    if metrics.stopped_reason:
        print(f"  STOPPED EARLY: {metrics.stopped_reason}")
    print(f"  chat requests: {metrics.requests}  errors: {sum(metrics.errors_by_status.values())}  "
          f"429s: {metrics.rate_limited}  dropped streams: {metrics.dropped}  achieved RPS: {achieved_rps:.2f}")
    if metrics.ttft:
        print(f"  time-to-first-token p50/p95/p99 (s): "
              f"{percentile(metrics.ttft, 50):.2f} / {percentile(metrics.ttft, 95):.2f} / {percentile(metrics.ttft, 99):.2f}")
    if metrics.total_time:
        print(f"  total answer time   p50/p95/p99 (s): "
              f"{percentile(metrics.total_time, 50):.2f} / {percentile(metrics.total_time, 95):.2f} / {percentile(metrics.total_time, 99):.2f}")


def write_report(path: Path, target: str, results, args):
    lines = [
        "# Load test report", "",
        f"- Target: {target}",
        f"- Started: {datetime.now(timezone.utc).isoformat()}",
        f"- Stages: {args.stages}",
        f"- Stage duration: {args.stage_seconds}s",
        f"- Burst: {args.burst_pct}% of each stage, think time: {args.think_min}-{args.think_max}s",
        f"- Global request cap: {args.max_requests or 'none'}",
        f"- Off-topic question ratio: {args.off_topic_ratio:.0%}",
        f"- Unique question suffix: {'on' if args.unique_questions else 'off'} "
        f"(on -> embedding_cache and the diagram-exists cache cannot hit in this run)",
        "",
    ]
    for concurrency, m, stage_start_utc, stage_end_utc in results:
        achieved_rps = m.requests / args.stage_seconds if args.stage_seconds else 0.0
        lines += [
            f"## Stage: {concurrency} concurrent students", "",
            f"- Stage start (UTC): {stage_start_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}",
            f"- Stage end (UTC): {stage_end_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        ]
        if m.stopped_reason:
            lines.append(f"- STOPPED EARLY: {m.stopped_reason}")
        lines += [
            f"- chat requests: {m.requests}",
            f"- errors by HTTP status: {m.errors_by_status or 'none'}",
            f"- 429 (rate limited) count: {m.rate_limited}",
            f"- dropped/failed streams: {m.dropped}",
            f"- achieved requests/sec: {achieved_rps:.2f}",
        ]
        if m.ttft:
            lines.append(
                f"- time to first token p50/p95/p99 (s): "
                f"{percentile(m.ttft, 50):.2f} / {percentile(m.ttft, 95):.2f} / {percentile(m.ttft, 99):.2f}"
            )
        if m.total_time:
            lines.append(
                f"- total answer time p50/p95/p99 (s): "
                f"{percentile(m.total_time, 50):.2f} / {percentile(m.total_time, 95):.2f} / {percentile(m.total_time, 99):.2f}"
            )
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


async def cmd_run(args):
    target = validate_target(args.target)
    loadtest_key = require_env("LOADTEST_KEY")
    # Needed every run now, not just for setup/cleanup: a stale-token refresh and the pro-plan
    # check below both talk to Supabase directly, before any stage starts.
    supabase_url = require_staging_supabase_url()
    service_key = require_env("STAGING_SUPABASE_SERVICE_KEY")
    if not STATE_FILE.exists():
        fail(f"no {STATE_FILE.name} -- run `loadtest.py setup --count N` first")
    users = json.loads(STATE_FILE.read_text())
    if not users:
        fail("state file has no users -- setup failed earlier?")

    stages = [int(s.strip()) for s in args.stages.split(",") if s.strip()]
    state = RunState(args.max_requests)
    RESULTS_DIR.mkdir(exist_ok=True)
    report_path = RESULTS_DIR / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.md"

    def handle_sigint(_signum, _frame):
        if state.stop:
            print("\nForce quitting.")
            raise SystemExit(1)
        print("\nStopping (Ctrl+C again to force quit)...")
        state.stop = True
    signal.signal(signal.SIGINT, handle_sigint)

    token_max_age_seconds = args.token_max_age_minutes * 60
    results = []
    limits = httpx.Limits(max_connections=max(stages) + 50, max_keepalive_connections=max(stages) + 50)
    async with httpx.AsyncClient(timeout=90, limits=limits) as client:
        await preflight_check(client, target)
        for concurrency in stages:
            if state.stop:
                break
            await _ensure_fresh_tokens(users, supabase_url, service_key, token_max_age_seconds)
            pool = select_pool(users, concurrency)

            pct_non_pro, non_pro_count, pool_size = await _check_pro_plan(pool, supabase_url, service_key)
            if pct_non_pro > args.max_non_pro_pct:
                fail(
                    f"{non_pro_count}/{pool_size} ({pct_non_pro:.1f}%) of this stage's test accounts are not "
                    f"on the 'pro' plan -- over the {args.max_non_pro_pct:.0f}% threshold, refusing to start "
                    f"(this is exactly the mistake that invalidated the last run: students falling back off "
                    f"the pro path). Re-run `setup --count N` with STAGING_ADMIN_PASSWORD set, or raise plans "
                    f"by hand via /admin/set-user-plan, then retry."
                )

            stage_start_utc = datetime.now(timezone.utc)
            print(f"\n=== Stage: {concurrency} concurrent students for {args.stage_seconds}s "
                  f"(start {stage_start_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}) ===")
            metrics = await run_stage(client, pool, target, args.stage_seconds, state,
                                       args.think_min, args.think_max, args.burst_pct, args.stagger_seconds,
                                       loadtest_key, args.off_topic_ratio,
                                       error_rate_threshold=args.max_error_rate / 100,
                                       unique_questions=args.unique_questions)
            stage_end_utc = datetime.now(timezone.utc)
            results.append((concurrency, metrics, stage_start_utc, stage_end_utc))
            print(f"  end {stage_end_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}")
            print_stage_summary(concurrency, metrics, args.stage_seconds)

    write_report(report_path, target, results, args)
    print(f"\nReport written to {report_path}")


# ---------------------------------------------------------------- CLI

def build_parser():
    parser = argparse.ArgumentParser(description="Load-test driver for the NEET AI staging backend only.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="create N test accounts on staging")
    p_setup.add_argument("--count", type=int, required=True)
    p_setup.add_argument("--target", default=DEFAULT_TARGET)
    p_setup.add_argument("--append", action="store_true",
                          help="add --count new accounts on top of the existing state file instead "
                               "of refusing when one already exists; never touches the accounts already there")

    sub.add_parser("seed-ncert", help="insert ~8 dummy LOADTEST-marked ncert_content rows so "
                                       "FAKE_EMBEDDINGS' on-topic path has something real to match")

    p_cleanup = sub.add_parser("cleanup", help="delete the test accounts created by setup, the "
                                                "LOADTEST ncert_content rows created by seed-ncert, and their rows")
    p_cleanup.add_argument("--dry-run", action="store_true", help="print what would be deleted, without deleting anything")

    sub.add_parser("refresh-tokens", help="re-sign-in the existing test accounts (no new accounts created)")

    p_run = sub.add_parser("run", help="run the ramp plan against staging")
    p_run.add_argument("--target", default=DEFAULT_TARGET)
    p_run.add_argument("--stages", default="50,100,250,500,1000", help="comma-separated concurrency levels")
    p_run.add_argument("--stage-seconds", type=float, default=300.0, help="how long to hold each stage")
    p_run.add_argument("--think-min", type=float, default=20.0)
    p_run.add_argument("--think-max", type=float, default=60.0)
    p_run.add_argument("--burst-pct", type=float, default=0.0, help="%% of each stage's students that fire at once")
    p_run.add_argument("--stagger-seconds", type=float, default=5.0, help="spread for non-burst students' first request")
    p_run.add_argument("--max-requests", type=int, default=0, help="global cap across the whole run, 0 = unlimited")
    p_run.add_argument("--token-max-age-minutes", type=float, default=40.0,
                        help="auto-refresh every account's sign-in token if the oldest one is older than this, before each stage")
    p_run.add_argument("--max-non-pro-pct", type=float, default=5.0,
                        help="refuse to start a stage if more than this %% of its accounts are not on the 'pro' plan")
    p_run.add_argument("--off-topic-ratio", type=float, default=0.15,
                        help="fraction (0-1) of questions drawn from OFFTOPIC_QUESTIONS instead of QUESTIONS -- "
                             "matches server.py's FAKE_EMBEDDINGS off-topic/on-topic split to real traffic's own shape")
    p_run.add_argument("--max-error-rate", type=float, default=5.0,
                        help="stop the current stage early (same as Ctrl+C) if its own live error rate -- non-200 "
                             "responses and dropped/failed streams, over all /chat attempts so far -- goes over this "
                             "%% once at least 20 requests have completed. Also stops early if /health/ready fails "
                             "for more than 30s straight; both checks run every 5s via _stage_watchdog.")
    p_run.add_argument("--unique-questions", action=argparse.BooleanOptionalAction, default=True,
                        help="append a short random suffix to every request's question text (default on; pass "
                             "--no-unique-questions to turn it off) so this tool's fixed 28-question pool never "
                             "makes server.py's own per-question-text Redis caches (embedding_cache, the "
                             "diagram-exists cache) hit more often than real student traffic ever would -- see "
                             "build_question_text's own docstring")

    return parser


def main():
    args = build_parser().parse_args()
    if args.command == "setup":
        asyncio.run(cmd_setup(args))
    elif args.command == "seed-ncert":
        asyncio.run(cmd_seed_ncert(args))
    elif args.command == "cleanup":
        asyncio.run(cmd_cleanup(args))
    elif args.command == "refresh-tokens":
        asyncio.run(cmd_refresh_tokens(args))
    elif args.command == "run":
        asyncio.run(cmd_run(args))


if __name__ == "__main__":
    main()
