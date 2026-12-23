"""Local stand-in for Supabase's PostgREST + Auth REST surface, used only by the local /chat
load test (see tools/loadtest/README.md). Never talks to a real Supabase project -- every
response is canned, and filters in the query string are ignored on purpose: this only needs to
be "valid enough" for the code paths /chat's pipeline actually exercises (auth, plan lookup,
daily-budget usage rows, NCERT retrieval, usage/media logging), not real relational behaviour.

Every response (including the generic catch-all) sleeps a random 20-80ms first, standing in for
a real small-row round trip to Supabase's edge.
"""
import hashlib
import os
import random
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()

DELAY_MIN_S = float(os.environ.get("FAKE_SUPABASE_DELAY_MIN_MS", "20")) / 1000.0
DELAY_MAX_S = float(os.environ.get("FAKE_SUPABASE_DELAY_MAX_MS", "80")) / 1000.0

# One canned NCERT passage, long enough to look like a real retrieved chunk, reused for every
# match_ncert* RPC call regardless of the query -- see this module's own docstring for why exact
# relevance doesn't matter here.
_NCERT_PARAGRAPH = (
    "The human heart is a four-chambered muscular organ that pumps blood throughout the body. "
    "The right atrium receives deoxygenated blood from the vena cavae, and the right ventricle "
    "pumps it to the lungs via the pulmonary artery. Oxygenated blood returns to the left atrium "
    "through the pulmonary veins and is pumped to the rest of the body by the left ventricle "
    "through the aorta."
) * 2

_MATCH_NCERT_ROWS = [
    {"content": _NCERT_PARAGRAPH, "similarity": 0.92, "subject": "Biology",
     "chapter_name": "Body Fluids and Circulation", "chapter_name_en": "Body Fluids and Circulation",
     "language": "en", "class": "11"},
    {"content": _NCERT_PARAGRAPH, "similarity": 0.87, "subject": "Biology",
     "chapter_name": "Body Fluids and Circulation", "chapter_name_en": "Body Fluids and Circulation",
     "language": "en", "class": "11"},
]


def _user_from_token(request: Request) -> dict:
    """Any non-empty bearer token is accepted and mapped to a stable fake user id/email -- this
    is the local fake standing in for a real Supabase Auth session, not a security bypass of
    server.py itself (which never changes): server.py always re-verifies the token against
    whatever SUPABASE_URL points at, and here that's this process."""
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        return {}
    uid = hashlib.sha1(token.encode()).hexdigest()[:24]
    return {"id": f"ltest-{uid}", "email": f"{uid}@loadtest.local"}


@app.middleware("http")
async def _artificial_latency(request: Request, call_next):
    import asyncio
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed = time.perf_counter() - t0
    target = random.uniform(DELAY_MIN_S, DELAY_MAX_S)
    remaining = target - elapsed
    if remaining > 0:
        await asyncio.sleep(remaining)
    return response


@app.get("/auth/v1/user")
async def auth_user(request: Request):
    user = _user_from_token(request)
    if not user:
        return JSONResponse({"error": "invalid token"}, status_code=401)
    return JSONResponse(user)


@app.get("/rest/v1/user_plan")
async def user_plan(request: Request):
    # free by default; a request can ask for a specific plan via user_id=eq.pro-<token-hash> or
    # similar, but the load generator doesn't bother -- every simulated student is "free", which
    # is the most request-shaped (no Pro/Max-only branches) and the common real-world case.
    return JSONResponse([{"plan": "free"}])


@app.get("/rest/v1/embedding_cache")
async def embedding_cache_get():
    return JSONResponse([])  # always a cache miss -> the real embeddings fake is hit every time


@app.post("/rest/v1/rpc/match_ncert")
@app.post("/rest/v1/rpc/match_ncert_v2_hybrid")
@app.post("/rest/v1/rpc/match_ncert_hi_gemini")
async def match_ncert():
    return JSONResponse(_MATCH_NCERT_ROWS)


@app.post("/rest/v1/rpc/{fn_name}")
async def rpc_catchall(fn_name: str):
    return JSONResponse(None)


@app.api_route("/rest/v1/{table_path:path}", methods=["GET", "POST", "PATCH", "PUT", "DELETE"])
async def rest_catchall(table_path: str, request: Request):
    if request.method == "GET":
        return JSONResponse([], headers={"content-range": "0-0/0"})
    try:
        body = await request.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        echoed = [body]
    elif isinstance(body, list):
        echoed = body
    else:
        echoed = []
    status = 201 if request.method == "POST" else 200
    return JSONResponse(echoed, status_code=status)


@app.get("/storage/v1/object/{bucket_path:path}")
async def storage_get(bucket_path: str):
    # Not exercised by the load generator (fresh image/PDF attachments carry raw bytes inline,
    # never a Storage reference) -- present only so a stray history/ref code path fails cleanly
    # with a 404 instead of a connection error, matching "object not found" on a real bucket.
    return JSONResponse({"error": "not found"}, status_code=404)


@app.get("/{full_path:path}")
async def generic_catchall(full_path: str):
    return JSONResponse([])
