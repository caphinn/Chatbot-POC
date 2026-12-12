"""Async PostgreSQL checkpointer + connection pool (G4).

* One `AsyncConnectionPool` for the whole process; `AsyncPostgresSaver(pool).setup()` once, at startup.
* NO silent fallback: if Postgres is unreachable at startup, `open_checkpointer()` raises and the process does not start.
  Only an explicit `ALLOW_MEMORY_FALLBACK=1` (dev/test) switches to MemorySaver -- with a WARN every turn and
  `state_backend: "memory"` in /api/meta.
* Windows: psycopg async cannot run on ProactorEventLoop. Start the server through `run_app.py` (it selects the
  SelectorEventLoop policy) or use Docker/WSL.
* `thread_owner` (our own table, not LangGraph's) records who a thread belongs to and when it was last used.
* Checkpoints are only removed through the saver's own `adelete_thread` / `aprune`, never with our own DELETEs.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone

from . import config

logger = logging.getLogger("app.chat_db")

_pool = None            # psycopg_pool.AsyncConnectionPool | None
_saver = None
_backend = "none"       # "postgres" | "memory" | "none"
_memory_owners: dict[str, str] = {}      # thread_owner stand-in for the dev/test memory backend

_OWNER_DDL = """
CREATE TABLE IF NOT EXISTS thread_owner (
    thread_id    TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


class ThreadForbidden(Exception):
    """The thread belongs to another user."""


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
        async with pool.connection() as conn:
            await conn.execute(_OWNER_DDL)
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
    _memory_owners.clear()


def _require_postgres() -> None:
    if _backend != "postgres" or _pool is None:
        raise RuntimeError(f"this operation needs the PostgreSQL backend (state_backend={_backend})")


async def ensure_thread(thread_id: str, user_id: str) -> None:
    """Claim a new thread for `user_id`, or confirm that it already is theirs (and mark it as used now).

    One statement, so two users racing on the same new id get exactly one winner. Raises `ThreadForbidden`.
    A thread that existed before this table did has no owner yet: the first caller claims it.
    """
    if _backend == "memory":
        if _memory_owners.setdefault(thread_id, user_id) != user_id:
            raise ThreadForbidden(thread_id)
        return
    _require_postgres()
    async with _pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO thread_owner (thread_id, user_id) VALUES (%s, %s) "
            "ON CONFLICT (thread_id) DO UPDATE SET last_seen_at = now() WHERE thread_owner.user_id = EXCLUDED.user_id "
            "RETURNING user_id", (thread_id, user_id))
        if await cur.fetchone() is None:
            raise ThreadForbidden(thread_id)


async def _delete_owners(thread_ids: list[str]) -> None:
    async with _pool.connection() as conn:
        await conn.execute("DELETE FROM thread_owner WHERE thread_id = ANY(%s)", (thread_ids,))


async def delete_thread(thread_id: str) -> None:
    """Remove every checkpoint of a thread (through the saver) and its owner row. Errors are NOT swallowed."""
    if _backend == "memory":
        _saver.delete_thread(thread_id)
        _memory_owners.pop(thread_id, None)
        return
    _require_postgres()
    await _saver.adelete_thread(thread_id)
    await _delete_owners([thread_id])


# ---------------------------------------------------------------------------- pruning
async def list_idle_threads(older_than: timedelta) -> list[str]:
    """Threads whose latest activity (checkpoint `ts`, or a request recorded in `thread_owner`) is older than this."""
    _require_postgres()
    cutoff = datetime.now(timezone.utc) - older_than            # wall clock on purpose: POC_NOW must not delete data
    async with _pool.connection() as conn:
        cur = await conn.execute(
            "SELECT thread_id FROM ("
            "  SELECT thread_id, max((checkpoint->>'ts')::timestamptz) AS ts FROM checkpoints GROUP BY thread_id"
            "  UNION ALL"
            "  SELECT thread_id, last_seen_at FROM thread_owner"
            ") activity GROUP BY thread_id HAVING max(ts) < %s ORDER BY max(ts), thread_id", (cutoff,))
        return [r["thread_id"] for r in await cur.fetchall()]


# What `aprune` would remove, per strategy. "heads" = the latest checkpoint of each namespace (this graph has no
# subgraphs or DeltaChannels, so the library keeps exactly those for keep_latest).
_PREVIEW_DELETE = """
SELECT (SELECT count(*) FROM checkpoints       WHERE thread_id = %(t)s) AS checkpoints,
       (SELECT count(*) FROM checkpoint_blobs  WHERE thread_id = %(t)s) AS blobs,
       (SELECT count(*) FROM checkpoint_writes WHERE thread_id = %(t)s) AS writes,
       (SELECT count(*) FROM thread_owner      WHERE thread_id = %(t)s) AS owner
"""
_PREVIEW_KEEP_LATEST = """
WITH heads AS (
    SELECT DISTINCT ON (checkpoint_ns) checkpoint_ns, checkpoint_id, checkpoint FROM checkpoints
    WHERE thread_id = %(t)s ORDER BY checkpoint_ns, checkpoint_id DESC
), old AS (
    SELECT c.checkpoint_ns, c.checkpoint_id, c.checkpoint FROM checkpoints c
    WHERE c.thread_id = %(t)s
      AND (c.checkpoint_ns, c.checkpoint_id) NOT IN (SELECT checkpoint_ns, checkpoint_id FROM heads)
), freed AS (
    SELECT o.checkpoint_ns, v.key AS channel, v.value AS version
    FROM old o CROSS JOIN LATERAL jsonb_each_text(o.checkpoint -> 'channel_versions') v
    EXCEPT
    SELECT h.checkpoint_ns, v.key, v.value
    FROM heads h CROSS JOIN LATERAL jsonb_each_text(h.checkpoint -> 'channel_versions') v
)
SELECT (SELECT count(*) FROM old) AS checkpoints,
       (SELECT count(*) FROM checkpoint_blobs b JOIN freed f
          ON b.checkpoint_ns = f.checkpoint_ns AND b.channel = f.channel AND b.version = f.version
         WHERE b.thread_id = %(t)s) AS blobs,
       (SELECT count(*) FROM checkpoint_writes w JOIN old o
          ON w.checkpoint_ns = o.checkpoint_ns AND w.checkpoint_id = o.checkpoint_id
         WHERE w.thread_id = %(t)s) AS writes,
       0 AS owner
"""


async def preview_prune(thread_ids: list[str], strategy: str) -> dict[str, dict]:
    """Rows each thread would lose (read only): {thread_id: {checkpoints, blobs, writes, owner}}."""
    _require_postgres()
    sql = {"delete": _PREVIEW_DELETE, "keep_latest": _PREVIEW_KEEP_LATEST}[strategy]
    out = {}
    async with _pool.connection() as conn:
        for t in thread_ids:
            cur = await conn.execute(sql, {"t": t})
            out[t] = dict(await cur.fetchone())
    return out


async def prune_threads(thread_ids: list[str], strategy: str = "keep_latest") -> None:
    """`aprune` with one retry on a concurrency error. `delete` also drops the `thread_owner` rows."""
    from psycopg import errors

    _require_postgres()
    for attempt in (1, 2):
        try:
            await _saver.aprune(thread_ids, strategy=strategy)          # a single str raises TypeError in the library
            break
        except (errors.SerializationFailure, errors.DeadlockDetected) as e:
            if attempt == 2:
                raise
            logger.warning(f"[chat_db] prune hit a concurrency error, retrying once: {e!r}")
    if strategy == "delete" and thread_ids:
        await _delete_owners(list(thread_ids))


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
