# Local load test harness

Finds where one `python server.py` process (Railway's current deploy shape: single uvicorn
worker, no `workers=`) saturates, without ever calling Supabase, DeepSeek, Qwen, OpenAI or
Gemini for real. Everything here is scripts and JSON result snapshots; `server.py` itself is
never edited.

## Layout
- `fakes/fake_supabase.py`, `fakes/fake_llm.py` -- canned local stand-ins for Supabase's REST/Auth
  API and the DeepSeek(Anthropic)/Qwen(OpenAI)/OpenAI-embeddings/Gemini APIs. `fakes/run_fakes.py`
  serves both on fixed ports.
- `harness/boot.py` -- imports the real `server.py`, but only after monkeypatching
  `anthropic.Anthropic/AsyncAnthropic` and `openai.OpenAI/AsyncOpenAI` (and `genai.Client`, unused
  but patched defensively) so every hardcoded real `base_url` in `server.py` is redirected to the
  local fakes, and after setting dummy credentials + `SUPABASE_URL` so the real module-level
  client construction never fails or reaches the network. `python boot.py` mirrors
  `python server.py` for a single worker; `uvicorn boot:app --workers N` re-applies the same
  patch fresh in every worker process (confirmed `--workers` does spawn real OS processes here
  on Windows -- it just needs ~15-20s to finish starting all of them).
- `loadgen/run_step.py` -- one concurrency step: realistic students (70% idle, reading every
  20-40s; 30% active, back-to-back `/chat` every ~15s, 10% NCERT-heavy text, occasional
  `/pyq-browse`), each with a distinct account/device/IP identity so the real per-account/
  per-device rate limiter behaves as it would for real distinct students. Samples the server
  process tree's CPU/RSS every second and pings `/health` every 200ms as an event-loop-
  responsiveness proxy throughout.

## Reproducing
```
python fakes/run_fakes.py                      # background, once
FAKE_SUPABASE_PORT=8801 FAKE_LLM_PORT=8802 PORT=8000 python harness/boot.py   # 1 worker
# or: FAKE_SUPABASE_PORT=8801 FAKE_LLM_PORT=8802 python -m uvicorn boot:app --workers N --port 8000
python loadgen/run_step.py --concurrency 500 --duration 120 --ramp 15 \
    --base-url http://127.0.0.1:8000 --pid <server pid> --label step500 --out results/step500.json
```

## Known gaps / honesty notes
- This machine (4 physical / 8 logical cores, ~16GB RAM) is not Railway's box; only relative
  scaling (1 vs 2 vs 4 workers, which function is hottest) should travel, not absolute numbers.
- The fakes are deliberately shallow (canned rows, no real relational/filter behavior) -- enough
  for the code paths this test exercises (auth, `/me/settings`, chat sync, PYQ reads, NCERT
  retrieval, DeepSeek/Qwen streaming, OpenAI embeddings), not a full Supabase/provider replacement.
- No image/PDF-attached doubts are simulated, so the real Gemini call path is never exercised
  (the patch to it is defense-in-depth only).
- "Event-loop lag" is approximated by external `/health` ping latency (a sync endpoint, so it
  also reflects anyio threadpool dispatch), not an in-process asyncio loop-delay sample --
  `server.py` was not instrumented to keep this change entirely out of its code.
