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
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from . import chat_db, config, governed_client, graph, thread_lock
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
STATE_DOWN_TEXT = "ระบบจัดเก็บบทสนทนาไม่พร้อมใช้งานชั่วคราว ลองใหม่อีกครั้งครับ"


# a UUID, with or without hyphens (anything else -> 422)
THREAD_ID = Field(max_length=255, pattern=r"^([0-9a-fA-F]{32}|[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$")


class ChatIn(BaseModel):
    thread_id: str = THREAD_ID
    text: str
    # DEV AUTH SIMULATOR: in production the role/user come from the JWT that the Go backend verifies, never from the
    # request body. Here the POC UI sends them so we can demo RBAC; they are forwarded to the Governed API as
    # X-User-Role / X-User-Id headers.
    role: str = "manager"
    user_id: str = "poc-user"


class ResetIn(BaseModel):
    thread_id: str = THREAD_ID
    user_id: str = "poc-user"      # DEV AUTH SIMULATOR, as in ChatIn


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


def _error(status: int, code: str, text: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={**extra, "error": {"code": code, "text": text}})


async def _enter_thread(thread_id: str, user_id: str) -> JSONResponse | None:
    """Gate in front of the graph: ownership first, then the per-thread lock. Returns an error response, or None when
    the caller may proceed -- it then holds the lock and MUST call `thread_lock.release(thread_id)`."""
    try:
        await chat_db.ensure_thread(thread_id, user_id)
    except chat_db.ThreadForbidden:
        logger.warning(f"[API] THREAD_FORBIDDEN thread_id='{thread_id}' user_id='{user_id}'")
        return _error(403, "THREAD_FORBIDDEN", "บทสนทนานี้เป็นของผู้ใช้คนอื่น")
    except Exception as e:
        if not graph._is_state_error(e):
            raise
        logger.error(f"[API] state store unavailable: {e!r}")
        return _error(503, "STATE_UNAVAILABLE", STATE_DOWN_TEXT)
    if not thread_lock.try_acquire(thread_id):
        logger.info(f"[API] THREAD_BUSY thread_id='{thread_id}'")
        return _error(409, "THREAD_BUSY", "กำลังตอบคำถามก่อนหน้าในบทสนทนานี้อยู่ รอสักครู่แล้วลองใหม่ครับ")
    return None


class _LockedSSE(EventSourceResponse):
    """Releases the thread lock when the response is over, however it ends: done, error, client gone, or a stream that
    never started. The body generator is closed first, so the graph run is stopped before the next turn may begin."""

    def __init__(self, content, *, thread_id: str, **kwargs):
        super().__init__(content, **kwargs)
        self.thread_id = thread_id

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self.body_iterator.aclose()
            finally:
                thread_lock.release(self.thread_id)


def _unavailable_stream(request_id: str) -> EventSourceResponse:
    async def gen():
        for name, data in [("status", {"stage": "understanding"}),
                           ("error", {"code": "STATE_UNAVAILABLE", "text": STATE_DOWN_TEXT}),
                           ("done", {"trace_id": request_id, "llm_calls": 0, "fail_count": None, "degraded": False})]:
            yield {"event": name, "data": json.dumps(data, ensure_ascii=False)}

    return EventSourceResponse(gen())


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request):
    """One-shot JSON reply, assembled from the same stream as /api/chat/stream."""
    refused = await _enter_thread(body.thread_id, body.user_id)
    if refused:
        return refused
    try:
        return await graph.chat_json(**_turn_args(body, request))
    except graph.TurnFailed as e:
        return _error(503, e.code, e.text)
    finally:
        thread_lock.release(body.thread_id)


@app.post("/api/chat/stream")
async def chat_stream(body: ChatIn, request: Request):
    """SSE: status -> card -> token... -> done (or fallback / error). See app/events.py.

    403 THREAD_FORBIDDEN / 409 THREAD_BUSY are plain JSON responses: no stream is opened. A state store that is down
    keeps the event contract (status -> error STATE_UNAVAILABLE -> done)."""
    refused = await _enter_thread(body.thread_id, body.user_id)
    args = _turn_args(body, request)
    if refused:
        return _unavailable_stream(args["request_id"]) if refused.status_code == 503 else refused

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

    return _LockedSSE(gen(), thread_id=body.thread_id, ping=15)


@app.post("/api/reset")
async def reset(body: ResetIn):
    refused = await _enter_thread(body.thread_id, body.user_id)
    if refused:
        return refused
    try:
        await graph.reset(body.thread_id)
    except Exception as e:
        logger.error(f"[API] reset FAILED for thread_id='{body.thread_id}': {e!r}")
        return _error(500, "RESET_FAILED", "ลบประวัติบทสนทนาไม่สำเร็จ ข้อมูลยังอยู่ในระบบ ลองใหม่อีกครั้งครับ", ok=False)
    finally:
        thread_lock.release(body.thread_id)
    return {"ok": True}
