"""FastAPI server: one-page POC UI + chat API.

  uvicorn app.main:app --reload --port 8000     (from the chatbot-with-idream folder)
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import config, graph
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

app = FastAPI(title="i-Dreams chatbot POC")
STATIC = Path(__file__).parent / "static"


class ChatIn(BaseModel):
    thread_id: str
    text: str
    role: str = "manager"


class ResetIn(BaseModel):
    thread_id: str


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/meta")
def meta():
    return {"llm": graph.llm.name, "now": config.now().isoformat(), "defer_threshold": config.FALLBACK_DEFER_THRESHOLD,
            "use_cases": USE_CASES, "fallbacks": FALLBACKS, "guards": GUARDS, "roles": ["manager", "viewer"]}


@app.get("/api/scenarios")
def get_scenarios():
    return scenarios()


@app.post("/api/chat")
def chat(body: ChatIn):
    return graph.chat(body.thread_id, body.text, body.role)


@app.post("/api/reset")
def reset(body: ResetIn):
    graph.reset(body.thread_id)
    return {"ok": True}
