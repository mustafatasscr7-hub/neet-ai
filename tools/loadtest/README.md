# /chat local load test

Finds how much concurrency one `server.py` uvicorn worker holds, and what blocks its event loop,
without ever calling a real AI provider, Supabase, Redis or Railway, and without touching
`server.py` itself. Everything here is scripts, local fake servers, and generated JSON result
snapshots under `results/` (gitignored by convention -- regenerate them by re-running).

## How it works

- `fakes/fake_supabase.py` -- a local FastAPI stand-in for Supabase's PostgREST + Auth REST API.
  Generic catch-all for most tables (canned small JSON, 20-80ms random delay); `match_ncert`/
  `match_ncert_v2_hybrid`/`match_ncert_hi_gemini` return one canned relevant-looking NCERT chunk;
  `/auth/v1/user` accepts any non-empty bearer token and maps it to a stable fake user id.
- `fakes/fake_llm.py` -- a local FastAPI stand-in for DeepSeek's Anthropic-compatible `/v1/messages`
  and Qwen's OpenAI-compatible `/chat/completions` + OpenAI's `/embeddings`, speaking each
  provider's real streaming (SSE) wire format. Per call: first token after a random 0.5-3s delay,
  then the rest of the answer streamed over a random 5-25s total duration (both re-rolled every
  request); a configurable fraction of calls fail instead (~70% before any token -- a safely
  retryable connection-time 429 -- ~30% partway through an already-started stream).
- `fakes/gemini_fakes.py` -- the image/PDF path (`gemini_client.aio.models.generate_content_stream`,
  `.files.upload/.get`, `.caches.create`) is monkeypatched directly on the SDK object instead of via
  wire-protocol faking: `google-genai`'s resumable file-upload protocol is nontrivial to reproduce
  faithfully, and DeepSeek/Qwen (the dominant text-doubt path, ~70% of traffic) already get full
  wire-protocol fidelity above. Same latency/failure config as fake_llm.py. Also monkeypatches
  `server._download_geoip_db` to a no-op -- the one real external network call (to db-ip.com, not a
  provider or Supabase) `server.py`'s own startup can otherwise make.
- `fakes/loop_monitor.py` -- installed into each worker process at startup (via a wrapped
  `app.router.lifespan_context`, run once the real event loop is already running). Two independent
  signals to one log file per worker PID: asyncio's own slow-callback debug warnings
  (`loop.set_debug(True)` + `slow_callback_duration`), and a 50ms heartbeat task that reports how
  much longer than 50ms an iteration actually took.
- `app.py` -- the uvicorn import target (`tools.loadtest.app:app`). Sets dummy credentials +
  `SUPABASE_URL`, redirects the `anthropic`/`openai` SDK classes' `base_url` to `fake_llm.py`
  *before* importing the real `server.py` (so its module-level client construction is already
  patched), then applies `gemini_fakes.install()` and the loop monitor. `server.py` is imported,
  never edited.
- `loadgen/` -- the load generator. `payloads.py` builds `/chat` bodies for the traffic mix (70%
  text, 20% image, 10% PDF -- a tiny in-memory JPEG/PDF, no Storage reference needed);
  `identities.py` gives every concurrent slot its own stable (bearer token, device id, IP), so the
  real per-account rate limiter treats each slot as a distinct student; `stage_runner.py` holds
  `concurrency` simultaneous streams open for a stage (each slot re-fires immediately on
  completion), staggering slot starts across a ramp window, and aborts the stage early if the
  running error rate passes 20%.
- `orchestrate.py` -- starts both fakes, then for each worker count starts the real app (via
  `app.py`) under `uvicorn --workers N`, waits for `/health`, and runs the 25/100/250/500/1000
  concurrency stages against it, sampling the server process tree's CPU/RSS every second
  throughout (and, separately, this orchestrator's OWN process -- the load generator can become
  the bottleneck instead of the server at high concurrency; see `generator_cpu_percent_*` /
  `generator_likely_bottleneck` in each stage's JSON) and reading every worker's loop-lag log back
  into a per-worker-count summary.

## Reproducing

From the worktree root, with its Python environment active (this repo's own `.venv`, or any
environment with `fastapi`, `uvicorn`, `httpx`, `psutil`, and this project's own `anthropic`/
`openai`/`google-genai`/`PyMuPDF`/`Pillow` already installed, since `server.py` imports them):

```
# 1 worker, all five concurrency stages, 60s held after each stage's ramp-up:
python -m tools.loadtest.orchestrate --workers 1 --concurrency 25,100,250,500,1000 --hold-s 60

# 2 workers, same stages:
python -m tools.loadtest.orchestrate --workers 2 --concurrency 25,100,250,500,1000 --hold-s 60

# both in one run (sequential, not simultaneous):
python -m tools.loadtest.orchestrate --workers 1,2 --concurrency 25,100,250,500,1000 --hold-s 60

# quick smoke test:
python -m tools.loadtest.orchestrate --workers 1 --concurrency 5 --hold-s 8
```

Must be run as `-m tools.loadtest.orchestrate` from the worktree root (not `python orchestrate.py`
directly), so `tools.loadtest.app` and the `loadgen`/`fakes` packages resolve correctly.

Results land in `tools/loadtest/results/`: one `w<workers>_c<concurrency>.json` per stage, one
`loop_summary_w<workers>.json` per worker count (parsed loop-lag log counts + example lines), a
combined `summary.json`, and `server_w<workers>.log` / `fake_supabase.log` / `fake_llm.log` (raw
subprocess output, for debugging a failed run).

Optional flags: `--error-abort-pct` (default 20), `--failure-rate` (0-1, default 0 -- a provider
429/mid-stream-drop rate to inject, e.g. `--failure-rate 0.05` for the spec's "optional 5 percent"
case), `--server-port`.

## Known gaps / honesty notes

- This machine's specs (see the chat report this was built for) are not Railway's box -- only
  relative scaling (1 vs 2 workers, which call is hottest) should travel, not absolute numbers.
- NCERT_V2_ENABLED and NCERT_SECTIONS_ENABLED stay at their real production defaults (both off),
  so the retrieval path tested is the one actually live today, not the experimental v2/sections
  paths.
- Every request sets `skip_cache: true` (so the shared answer cache, whose row shape this harness
  doesn't model, is never consulted) and `personalize: true` (exercised against the fake
  Supabase's generic empty-table fallback -- cheap, harmless, but not a real mistake/mock-wrong
  row).
- No Hindi traffic is generated, so the Gemini-embedding Hindi retrieval branch and
  `gemini_client.models.embed_content` are never exercised or faked.
- Image/PDF *history* (a follow-up turn relying on a previously-attached image/PDF via Supabase
  Storage) is never generated -- every image/PDF in this test is a fresh attachment on its own
  turn, so `_fetch_chat_upload_*_bytes`'s real Storage GET is never exercised (the fake Supabase's
  `/storage/v1/object/...` route just 404s if anything ever did reach it).
- Without `REDIS_URL` set (this harness never sets it, matching the real no-Redis-configured
  default), the per-account/device/IP rate limiter and the `/chat` duplicate-request guard are
  each worker process's OWN in-memory state -- under `--workers 2`, the same account landing on
  two different workers is rate-limited independently by each, not against a shared count. This
  harness's distinct-identity-per-slot design avoids tripping real limits either way, but it's
  worth knowing if these numbers are ever compared against a Redis-backed deployment.
- `rate_limit`'s per-IP backstop and the admin-dashboard multi-worker mirror tables
  (`admin_jobs`/`mock_locks`, see `6b1c80a`) are never specifically exercised/validated here --
  this harness's fake Supabase answers any table generically, which is enough for them not to
  crash anything, not a real test of that feature.
