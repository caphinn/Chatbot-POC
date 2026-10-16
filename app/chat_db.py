"""PostgreSQL Checkpoint & Chat History Management.

Provides the PostgresSaver checkpointer instance and helper functions for session / thread history.
"""
from __future__ import annotations

import atexit
import psycopg
from langgraph.checkpoint.postgres import PostgresSaver

from . import config

_conn: psycopg.Connection | None = None
_checkpointer: PostgresSaver | None = None


def get_connection() -> psycopg.Connection:
    global _conn
    if _conn is None or _conn.closed:
        _conn = psycopg.connect(config.POSTGRES_DSN, autocommit=True, connect_timeout=3)
    return _conn


def get_checkpointer():
    global _checkpointer
    if _checkpointer is None:
        try:
            conn = get_connection()
            _checkpointer = PostgresSaver(conn)
            _checkpointer.setup()
        except Exception as e:
            print(f"[WARN] PostgreSQL not available on port 5433 ({e}). Falling back to MemorySaver for session state.")
            from langgraph.checkpoint.memory import MemorySaver
            _checkpointer = MemorySaver()
    return _checkpointer


def delete_thread(thread_id: str) -> None:
    """Clear checkpoint history for a specific thread."""
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM checkpoints WHERE thread_id = %s", (thread_id,))
            cur.execute("DELETE FROM checkpoint_blobs WHERE thread_id = %s", (thread_id,))
            cur.execute("DELETE FROM checkpoint_writes WHERE thread_id = %s", (thread_id,))
    except Exception:
        pass


@atexit.register
def _cleanup():
    global _conn
    if _conn is not None and not _conn.closed:
        try:
            _conn.close()
        except Exception:
            pass
