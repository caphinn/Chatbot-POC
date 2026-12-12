"""Shared setup for the database tests (test_prune, test_thread_owner, test_memory). Import BEFORE anything from app.

Needs Postgres + MongoDB up and seeded (docker compose up -d; python scripts/seed_mongo.py). The Governed API runs
in-process and the MockLLM has no simulated delay. The tests create threads under random ids and only ever delete
those; point DATABASE_URL at a scratch database if you do not want the leftovers in your dev one.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

os.environ.setdefault("GOVERNED_MODE", "inprocess")
os.environ.setdefault("MOCK_CALL1_MS", "0")
os.environ.setdefault("MOCK_TOKEN_MS", "0")
if sys.platform == "win32":      # psycopg async needs the SelectorEventLoop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
_cfg = ROOT / "data" / "generated" / "risk_config.json"
if "POC_NOW" not in os.environ and _cfg.exists():
    os.environ["POC_NOW"] = json.loads(_cfg.read_text(encoding="utf-8"))["anchor_date"] + "T21:00:00+07:00"

logging.basicConfig(level=logging.CRITICAL)      # keep the PASS/FAIL lines readable

fails = 0


def check(name: str, cond) -> None:
    global fails
    fails += not cond
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


def tid() -> str:
    return str(uuid.uuid4())


def done() -> None:
    print("\nFAILED:", fails)
    sys.exit(1 if fails else 0)


async def rows(thread_id: str) -> dict:
    """Row counts of one thread in the three checkpoint tables."""
    from app import chat_db

    out = {}
    async with chat_db._pool.connection() as conn:
        for t in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            cur = await conn.execute(f"SELECT count(*) AS n FROM {t} WHERE thread_id = %s", (thread_id,))
            out[t] = (await cur.fetchone())["n"]
    return out


async def state(thread_id: str) -> dict:
    from app import graph

    return dict((await graph.GRAPH.aget_state({"configurable": {"thread_id": thread_id}})).values or {})
