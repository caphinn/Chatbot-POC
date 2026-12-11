"""FastAPI server: one-page POC UI + chat API (JSON and SSE).

  python run_app.py                     (recommended; selects the right asyncio loop on Windows)
  uvicorn app.main:app --port 8000      (Linux / Docker / WSL)

The Governed API lives in a separate process (gov_service, port 8081) unless GOVERNED_MODE=inprocess.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from . import chat_db, config, governed_client, graph
from .scenarios import FALLBACKS, GUARDS, USE_CASES, scenarios

# Ensure UTF-8 output on Windows terminal
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
    force=True,
)
logger = logging.getLogger("app.main")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await graph.startup()          # fail-fast here if Postgres is down (unless ALLOW_MEMORY_FALLBACK=1)
    try:
        yield
    finally:
        await graph.shutdown()


app = FastAPI(title="i-Dreams chatbot POC", lifespan=lifespan)
STATIC = Path(__file__).parent / "static"


class ChatIn(BaseModel):
    thread_id: str
    text: str
    # DEV AUTH SIMULATOR: in production the role/user come from the JWT that the Go backend verifies, never from the
    # request body. Here the POC UI sends them so we can demo RBAC; they are forwarded to the Governed API as
    # X-User-Role / X-User-Id headers.
    role: str = "manager"
    user_id: str = "poc-user"


class ResetIn(BaseModel):
    thread_id: str


def _turn_args(body: ChatIn, request: Request) -> dict:
    return dict(thread_id=body.thread_id, text=body.text, role=body.role, user_id=body.user_id,
                request_id=request.headers.get("x-request-id") or uuid.uuid4().hex,
                fault=request.headers.get("x-poc-fault"), gov_fault=request.headers.get("x-poc-gov-fault"))


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/meta")
def meta():
    return {"llm": graph.guard.name, "now": config.now().isoformat(), "defer_threshold": config.FALLBACK_DEFER_THRESHOLD,
            "use_cases": USE_CASES, "fallbacks": FALLBACKS, "guards": GUARDS, "roles": ["manager", "viewer"],
            "state_backend": chat_db.backend(), "governed_mode": config.GOVERNED_MODE,
            "llm_call_budget": config.LLM_CALL_BUDGET}


@app.get("/healthz")
async def healthz():
    pg, gov = await asyncio.gather(chat_db.ping(), governed_client.ping())
    ok = pg["ok"] and gov["ok"]
    return JSONResponse(status_code=200 if ok else 503, content={"ok": ok, "state_store": pg, "governed_api": gov})


@app.get("/api/scenarios")
def get_scenarios():
    return scenarios()


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request):
    """One-shot JSON reply, assembled from the same stream as /api/chat/stream."""
    try:
        return await graph.chat_json(**_turn_args(body, request))
    except graph.TurnFailed as e:
        return JSONResponse(status_code=503, content={"error": {"code": e.code, "text": e.text}})


@app.post("/api/chat/stream")
async def chat_stream(body: ChatIn, request: Request):
    """SSE: status -> card -> token... -> done (or fallback / error). See app/events.py."""
    args = _turn_args(body, request)

    async def gen():
        agen = graph.turn_events(**args)
        try:
            async for name, data in agen:
                if name.startswith("_"):
                    continue
                if await request.is_disconnected():
                    logger.info(f"[SSE] client disconnected -> cancelling turn (request_id={args['request_id']})")
                    break
                yield {"event": name, "data": json.dumps(data, ensure_ascii=False)}
        except asyncio.CancelledError:
            logger.info(f"[SSE] stream cancelled (request_id={args['request_id']})")
            raise
        finally:
            await agen.aclose()          # cancels the graph run if it is still going

    return EventSourceResponse(gen(), ping=15)


@app.post("/api/reset")
async def reset(body: ResetIn):
    await graph.reset(body.thread_id)
    return {"ok": True}
