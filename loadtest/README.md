# Staging load test

A standalone tool to find out how many concurrent students the staging backend and database can
handle, without spending any money on DeepSeek/Qwen/Gemini/OpenAI. It only runs against the
staging backend, never production, and only once that backend confirms it is in fake-AI mode.

Not imported by `server.py` or anything else in the app -- this is an operator's tool, run by
hand from this folder.

## Safety

- `validate_target()` in `loadtest.py` accepts exactly one host:
  `https://neet-ai-staging-production.up.railway.app`. Any other target, including anything
  that looks like production, is refused before a single request is sent.
- Before `setup` or `run` does anything else, it calls the target's own `/health/ready` and
  aborts unless the response shows `"env": "staging"` and `"fake_ai": true`.
- `setup`/`cleanup` refuse to touch `STAGING_SUPABASE_URL` unless it contains the staging
  project's own ref (`hyejyrvxkbvjecfapryj`).
- No secret is ever printed. `.loadtest_users.json` (created by `setup`) holds real session
  tokens for the test accounts -- it is git-ignored; do not commit it or paste it anywhere.

## Install

```
cd loadtest
pip install -r requirements.txt
```

## Environment variables

Set these locally (shell export, or a `.env` file in this folder -- `python-dotenv` loads one
automatically). These run on your own machine; they are never sent to the backend except where
noted.

| Variable | Used for |
|---|---|
| `STAGING_SUPABASE_URL` | the staging Supabase project's URL, for creating/deleting test accounts |
| `STAGING_SUPABASE_SERVICE_KEY` | that project's service-role key, for the same admin calls |
| `STAGING_ADMIN_PASSWORD` | optional: the staging backend's admin key, used once per test account during `setup` to raise its plan to "pro" so its daily token budget doesn't run out mid-test. Without this, accounts stay on the free plan's daily cap and will start getting real 402 "Daily limit reached" responses partway through a run -- harmless, but it means later stages test the 402 path instead of the generation path. |
| `LOADTEST_KEY` | sent as `X-Loadtest-Key` on every request to the staging backend, so its own per-IP rate limiter doesn't throttle this one machine. Must match the `LOADTEST_KEY` set on the staging Railway service (see below) |

None of these are read from, or written to, the main repo's own `.env`.

## Environment variables to set on the staging Railway service

Set these on the `neet-ai-staging` Railway service itself (names only -- see server.py for what
each does):

- `FAKE_AI_MODE` -- set to `true` for the whole duration of a load test, `false`/unset otherwise. `/health/ready`'s `fake_ai` field reflects this.
- `LOADTEST_KEY` -- same value as the local one above.
- `FAKE_EMBEDDINGS` -- optional, `true` to also fake OpenAI/Gemini embedding calls (otherwise they stay real, which is a small but nonzero cost).
- `FAKE_AI_FIRST_TOKEN_MS`, `FAKE_AI_TOKENS_PER_SEC`, `FAKE_AI_OUTPUT_TOKENS` -- optional tuning of the synthetic answer's timing/length; sensible defaults apply if unset.

`APP_ENV=staging` should already be set on that service; nothing here changes it.

## Running a test

```
python loadtest.py setup --count 1000
python loadtest.py seed-ncert
python loadtest.py refresh-tokens
python loadtest.py run --stages 50,100,250,500,1000 --stage-seconds 300
python loadtest.py cleanup
```

- `setup --count N` creates `N` test accounts (`loadtest+0@example.invalid` .. `loadtest+N-1@...`)
  on the staging Supabase project and signs each one in, saving their ids/tokens/`signed_in_at` to
  `.loadtest_users.json`. Create at least as many accounts as your largest stage's concurrency,
  so every virtual student gets its own account.
- `refresh-tokens` re-signs in every account already in `.loadtest_users.json` with its own
  stored password -- it never creates an account, and never touches plan. Supabase session
  tokens live 1 hour; if `setup` ran more than ~40 minutes before `run`, re-run this first, or
  every account's token will have expired and `/chat` will silently fall back to the free/guest
  path instead of exercising the pro path you meant to test (this is exactly what invalidated an
  earlier run -- see the report for `2026-12-28T14:38`, 147/197 requests 402'd because every
  student had fallen off pro).
- `run` holds each comma-separated concurrency level in `--stages` for `--stage-seconds` (default
  5 minutes), with each virtual student looping: heartbeat, send one question over a streaming
  `/chat` call, read the stream to the end, call `/chats/sync`, then a random
  `--think-min`..`--think-max` second pause (default 20-60s) before its next question.
  `--burst-pct` makes that percentage of a stage's students send their question at the same
  moment instead of on their own staggered schedule (`--stagger-seconds` controls that stagger
  for everyone else). `--max-requests` is a global cap on `/chat` calls across the whole run, in
  case something runs away; Ctrl+C stops the current stage and skips the rest cleanly (press it
  again to force-quit immediately). Before every stage, `run` now also: (1) auto-refreshes every
  account's token if the oldest one is older than `--token-max-age-minutes` (default 40), the
  same re-sign-in `refresh-tokens` does by hand; (2) queries that stage's accounts' plans and
  refuses to start the stage -- with a clear message, not a silent bad result -- if more than
  `--max-non-pro-pct` (default 5%) of them are not on the `pro` plan.
- `--off-topic-ratio` (default 0.15) is the fraction of questions drawn from a deliberately
  off-topic pool (`OFFTOPIC_QUESTIONS` in loadtest.py) instead of the on-topic `QUESTIONS` pool --
  matches real traffic's own on-topic/off-topic split, and the server's FAKE_EMBEDDINGS mode
  reads the same classifier (`_is_off_topic_pyq_query`) to decide which of its two synthetic-
  vector modes a question gets, so this ratio is what actually determines how often NCERT
  retrieval takes its cheap single-match path (on-topic, matches a real row; off-topic, the gate
  fires immediately) versus its expensive multi-variant fallback.
- `--unique-questions` (default on; pass `--no-unique-questions` to turn it off) appends a short
  random suffix to every request's question text. Without it, this tool's fixed 28-question pool
  reused across every student/stage would make server.py's own per-question-text Redis caches
  (`embedding_cache`, the diagram-exists cache) hit far more often than real student traffic ever
  would -- real students essentially never type the exact same question text. The suffix never
  changes which pool a question came from or its on-topic/off-topic classification -- see
  `build_question_text`'s own docstring.
- `seed-ncert` inserts 8 dummy rows into `ncert_content` (2 subjects, 4 chapters each), so
  FAKE_EMBEDDINGS' on-topic path (`_fake_reference_embedding` on server.py) has a real row to
  anchor to instead of falling back to noise -- without it, nearly every on-topic question takes
  NCERT retrieval's expensive multi-variant merge-fallback path instead of the cheap single-match
  path real traffic actually hits. Every row's `chapter_name` starts with `LOADTEST` (the marker
  `cleanup` looks for) and every row shares the exact same made-up embedding vector, by design --
  see `_loadtest_embedding_vector`'s docstring in loadtest.py. Content is synthetic placeholder
  text only, never real NCERT/book text. Refuses to run twice in a row (run `cleanup` first) so
  rows never pile up.
- `cleanup` deletes exactly the accounts `setup` created (and their `active_sessions`,
  `usage_log` and `provider_usage_log` rows), the `LOADTEST`-marked `ncert_content` rows
  `seed-ncert` created, then removes `.loadtest_users.json`. Run it after every test; run it again
  (it's a no-op without a state file or LOADTEST rows) if you're ever unsure whether it already
  ran. `--dry-run` prints what would be deleted without deleting anything. As a safety net against
  a marker collision with real data, it refuses to delete more than 50 `ncert_content` rows in one
  go -- investigate before retrying if you ever see that.

Start with one or two low stages (e.g. `--stages 50,100`) before attempting the full ramp, to
confirm everything is wired up correctly.

## Reading a report

Each run writes `results/<UTC timestamp>.md` (git-ignored). Per stage it reports:

- **chat requests** -- total `/chat` calls completed (any status) during that stage.
- **errors by HTTP status** -- a count per non-200 status code (e.g. `{402: 12}` means 12 daily-
  budget-exceeded responses -- see `STAGING_ADMIN_PASSWORD` above if you're seeing a lot of these).
- **429 (rate limited) count** -- a subset of the above; students genuinely hitting their own
  per-account limit, not the per-IP limiter (that one is bypassed by `LOADTEST_KEY`).
- **dropped/failed streams** -- requests that raised an exception (timeout, connection reset)
  before a response was read.
- **achieved requests/sec** -- chat requests divided by the stage's wall-clock duration. Compare
  this against the stage's own concurrency and the configured think-time to see whether the
  backend is keeping up or falling behind (achieved RPS well below the naive
  `concurrency / average_think_time` estimate means requests are queuing or timing out).
- **time to first token / total answer time, p50/p95/p99** -- latency distribution for the
  requests that did complete with a 200. Since fake-AI mode's timing is controlled by
  `FAKE_AI_FIRST_TOKEN_MS`/`FAKE_AI_TOKENS_PER_SEC`, a rising p95/p99 here as concurrency climbs
  reflects real backend/event-loop queuing, not provider variance.

## What to watch during a run

- **Railway (the `neet-ai-staging` service)**: CPU and memory on its metrics tab, and how many
  replicas are running. Replica count is set by hand on this project, not autoscaled -- run your
  first stages at **1 replica** to find the single-instance ceiling, then redeploy at **3
  replicas** and re-run the same stages to see how the server-side limits (rate limiting,
  dedup) that are shared via Redis/DB behave across replicas versus the in-memory fallback.
- **Supabase (the staging project)**: the project's own dashboard for active connections and
  database CPU. `usage_log`/`active_sessions` writes and `/chats/sync` reads are the steady
  background load every stage generates; a connection count that keeps climbing without
  leveling off across a stage is worth investigating before increasing concurrency further.
