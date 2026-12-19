"""Runs both local fakes (Supabase stand-in, LLM/embeddings stand-in) in one process on two
fixed ports. Started once per load-test session, independent of the real server under test."""
import asyncio
import os
import sys

import uvicorn

sys.path.insert(0, os.path.dirname(__file__))
import fake_supabase
import fake_llm

SUPABASE_PORT = int(os.environ.get("FAKE_SUPABASE_PORT", "8801"))
LLM_PORT = int(os.environ.get("FAKE_LLM_PORT", "8802"))


async def main():
    servers = [
        uvicorn.Server(uvicorn.Config(fake_supabase.app, host="127.0.0.1", port=SUPABASE_PORT, log_level="warning")),
        uvicorn.Server(uvicorn.Config(fake_llm.app, host="127.0.0.1", port=LLM_PORT, log_level="warning")),
    ]
    print(f"fake supabase on :{SUPABASE_PORT}, fake llm on :{LLM_PORT}", flush=True)
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
