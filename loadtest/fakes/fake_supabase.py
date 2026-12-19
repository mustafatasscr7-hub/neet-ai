"""Local stand-in for Supabase's PostgREST + Auth REST surface, used only by the local load
test harness (see loadtest/README.md). Never talks to the real Supabase project. Every response
is canned; filters in the query string are ignored on purpose, since the load test only needs
"valid enough" shapes for the code paths it exercises (login, /me/settings, chats sync, pyq
reads, NCERT retrieval), not real relational behavior.
"""
import asyncio
import hashlib
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()

DELAY_SECONDS = int(os.environ.get("FAKE_SUPABASE_DELAY_MS", "30")) / 1000.0

_NCERT_PARAGRAPH = (
    "The human heart is a four-chambered muscular organ that pumps blood throughout the body. "
    "The right atrium receives deoxygenated blood from the vena cavae, and the right ventricle "
    "pumps it to the lungs via the pulmonary artery. Oxygenated blood returns to the left atrium "
    "through the pulmonary veins and is pumped to the rest of the body by the left ventricle "
    "through the aorta. The cardiac cycle consists of systole and diastole, regulated by the "
    "SA node (the natural pacemaker) and AV node, which coordinate the sequential contraction of "
    "the atria and ventricles."
) * 2

_PYQ_ROWS = [
    {
        "id": i, "subject": s, "chapter": c, "year": 2020 + (i % 5),
        "question_text": f"Sample NEET question {i} about {c}.",
        "option_a": "Option A", "option_b": "Option B", "option_c": "Option C", "option_d": "Option D",
        "answer": "A", "explanation": "Canned explanation for load-test fixture row.",
        "language": "en",
    }
    for i, (s, c) in enumerate([
        ("Biology", "Human Reproduction"), ("Physics", "Laws of Motion"),
        ("Chemistry", "Chemical Bonding"), ("Biology", "Cell Structure"),
        ("Physics", "Thermodynamics"),
    ])
]


def _user_from_token(request: Request) -> dict:
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        return {}
    uid = hashlib.sha1(token.encode()).hexdigest()[:24]
    return {"id": f"ltest-{uid}", "email": f"{uid}@loadtest.local"}


@app.middleware("http")
async def _artificial_latency(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed = time.perf_counter() - t0
    remaining = DELAY_SECONDS - elapsed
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
async def user_plan():
    return JSONResponse([{"plan": "pro"}])


@app.get("/rest/v1/user_settings")
async def user_settings():
    return JSONResponse([])


@app.get("/rest/v1/chats")
async def chats():
    return JSONResponse([])


@app.get("/rest/v1/embedding_cache")
async def embedding_cache_get():
    return JSONResponse([])  # always a cache miss -> exercises the real embeddings stub every time


@app.get("/rest/v1/pyq")
async def pyq_get():
    return JSONResponse(_PYQ_ROWS, headers={"content-range": f"0-{len(_PYQ_ROWS)-1}/{len(_PYQ_ROWS)}"})


@app.post("/rest/v1/rpc/match_ncert")
@app.post("/rest/v1/rpc/match_ncert_v2_hybrid")
@app.post("/rest/v1/rpc/match_ncert_hi_gemini")
async def match_ncert():
    rows = [
        {"content": _NCERT_PARAGRAPH, "similarity": 0.92, "subject": "Biology",
         "chapter_name": "Body Fluids and Circulation", "chapter_name_en": "Body Fluids and Circulation",
         "language": "en", "class": "11"},
        {"content": _NCERT_PARAGRAPH, "similarity": 0.87, "subject": "Biology",
         "chapter_name": "Body Fluids and Circulation", "chapter_name_en": "Body Fluids and Circulation",
         "language": "en", "class": "11"},
    ]
    return JSONResponse(rows)


@app.post("/rest/v1/rpc/match_pyq")
async def match_pyq():
    return JSONResponse([{**row, "similarity": 0.9} for row in _PYQ_ROWS[:3]])


@app.post("/rest/v1/rpc/{fn_name}")
async def rpc_catchall(fn_name: str):
    return JSONResponse([])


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


@app.get("/{full_path:path}")
async def generic_catchall(full_path: str):
    return JSONResponse([])
