"""Async PostgreSQL checkpointer + connection pool (G4).

* One `AsyncConnectionPool` for the whole process; `AsyncPostgresSaver(pool).setup()` once, at startup.
* NO silent fallback: if Postgres is unreachable at startup, `open_checkpointer()` raises and the process does not start.
  Only an explicit `ALLOW_MEMORY_FALLBACK=1` (dev/test) switches to MemorySaver -- with a WARN every turn and
  `state_backend: "memory"` in /api/meta.
* Windows: psycopg async cannot run on ProactorEventLoop. Start the server through `run_app.py` (it selects the
  SelectorEventLoop policy) or use Docker/WSL.
"""
from __future__ import annotations

import asyncio
import logging
import sys

from . import config

logger = logging.getLogger("app.chat_db")

_pool = None            # psycopg_pool.AsyncConnectionPool | None
_saver = None
_backend = "none"       # "postgres" | "memory" | "none"


def backend() -> str:
    return _backend


def warn_if_memory() -> None:
    """Call once per turn."""
    if _backend == "memory":
        logger.warning("[chat_db] state_backend=MEMORY (ALLOW_MEMORY_FALLBACK=1): state is lost on restart / not shared")


def _check_event_loop() -> None:
    if sys.platform == "win32":
        loop = asyncio.get_running_loop()
        if type(loop).__name__ == "ProactorEventLoop":
            raise RuntimeError(
                "psycopg async needs the SelectorEventLoop on Windows. Start with `python run_app.py` (sets "
                "WindowsSelectorEventLoopPolicy), avoid `uvicorn --reload`, or run in Docker/WSL.")


async def _open_postgres():
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    _check_event_loop()
    pool = AsyncConnectionPool(
        conninfo=config.POSTGRES_DSN, min_size=config.PG_POOL_MIN, max_size=config.PG_POOL_MAX, open=False,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0})
    await pool.open(wait=True, timeout=config.PG_CONNECT_TIMEOUT_S)     # raises PoolTimeout if unreachable
    try:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()                                             # once, at startup
    except Exception:
        await pool.close()
        raise
    return pool, saver


async def open_checkpointer():
    """Open the pool + saver. Call once from the FastAPI lifespan."""
    global _pool, _saver, _backend
    if _saver is not None:
        return _saver
    try:
        _pool, _saver = await _open_postgres()
        _backend = "postgres"
        logger.info(f"[chat_db] AsyncPostgresSaver ready (pool {config.PG_POOL_MIN}..{config.PG_POOL_MAX})")
    except Exception as e:
        if not config.ALLOW_MEMORY_FALLBACK:
            logger.error(f"[chat_db] PostgreSQL unavailable at startup and ALLOW_MEMORY_FALLBACK is not set: {e!r}")
            raise RuntimeError(f"PostgreSQL unavailable ({e!r}); refusing to start without durable state. "
                               f"Set ALLOW_MEMORY_FALLBACK=1 only for dev/test.") from e
        from langgraph.checkpoint.memory import MemorySaver
        logger.warning(f"[chat_db] PostgreSQL unavailable ({e!r}); ALLOW_MEMORY_FALLBACK=1 -> using MemorySaver")
        _pool, _saver, _backend = None, MemorySaver(), "memory"
    return _saver


async def close() -> None:
    global _pool, _saver, _backend
    if _pool is not None:
        await _pool.close()
    _pool, _saver, _backend = None, None, "none"


async def delete_thread(thread_id: str) -> None:
    """Clear checkpoint history for a thread (same 3 tables as before, via the shared pool)."""
    if _backend == "memory":
        _saver.delete_thread(thread_id)
        return
    if _pool is None:
        raise RuntimeError("chat_db is not open")
    async with _pool.connection() as conn:
        await conn.execute("DELETE FROM checkpoints WHERE thread_id = %s", (thread_id,))
        await conn.execute("DELETE FROM checkpoint_blobs WHERE thread_id = %s", (thread_id,))
        await conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = %s", (thread_id,))


async def ping() -> dict:
    """For /healthz. {"ok": bool, "backend": str, "detail"?: str}"""
    if _backend == "memory":
        return {"ok": True, "backend": "memory"}
    if _pool is None:
        return {"ok": False, "backend": _backend, "detail": "not open"}
    try:
        async with _pool.connection() as conn:
            await conn.execute("SELECT 1")
        return {"ok": True, "backend": "postgres"}
    except Exception as e:
        return {"ok": False, "backend": "postgres", "detail": repr(e)}
