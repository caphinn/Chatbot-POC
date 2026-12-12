"""Prune LangGraph checkpoints of idle threads. DRY RUN unless --apply is given.

  python scripts/prune_checkpoints.py                                  # thresholds from the env, show what would go
  python scripts/prune_checkpoints.py --compact-after-h 24 --apply     # keep only the latest checkpoint of idle threads
  python scripts/prune_checkpoints.py --retention-days 90 --apply      # delete idle threads completely

  compact (PRUNE_COMPACT_AFTER_H): `keep_latest` -- the chat can continue, older snapshots are gone
  expire  (RETENTION_DAYS):        `delete`      -- checkpoints and the thread_owner row are removed

Both are OFF until a value is set (retention periods are for SCGJWD / DPO to decide). Scheduling (cron / Task Scheduler)
is outside this POC: something has to call this script. Only one instance can run at a time (Postgres advisory lock).
A thread that receives a turn between the listing and an `expire` delete is not detected: schedule accordingly.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if sys.platform == "win32":      # psycopg async needs the SelectorEventLoop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from app import chat_db, config  # noqa: E402

LOCK_KEY = 0x1D7EA_0001          # arbitrary, private to this job
LABELS = {"delete": "expire", "keep_latest": "compact"}


async def plan(compact_after_h: float | None, retention_days: float | None) -> list[tuple[str, str, dict]]:
    """[(strategy, thread_id, rows that would be removed)] -- threads with nothing to remove are left out."""
    out: list[tuple[str, str, dict]] = []
    expired: list[str] = []
    if retention_days is not None:
        expired = await chat_db.list_idle_threads(timedelta(days=retention_days))
        rows = await chat_db.preview_prune(expired, "delete")
        out += [("delete", t, rows[t]) for t in expired]
    if compact_after_h is not None:
        gone = set(expired)
        idle = [t for t in await chat_db.list_idle_threads(timedelta(hours=compact_after_h)) if t not in gone]
        rows = await chat_db.preview_prune(idle, "keep_latest")
        out += [("keep_latest", t, rows[t]) for t in idle if any(rows[t].values())]
    return out


async def run(args) -> int:
    if args.compact_after_h is None and args.retention_days is None:
        print("Nothing to do: set PRUNE_COMPACT_AFTER_H / RETENTION_DAYS or pass --compact-after-h / --retention-days.")
        return 0
    await chat_db.open_checkpointer()
    try:
        if chat_db.backend() != "postgres":
            print("ERROR: PostgreSQL is not available (pruning does not work on the memory backend).")
            return 1
        async with chat_db._pool.connection() as conn:          # held for the whole run = the single-instance lock
            cur = await conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_KEY,))
            if not (await cur.fetchone())["ok"]:
                print("ERROR: another prune is already running.")
                return 1
            try:
                await prune(args)
            finally:
                await conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        return 0
    finally:
        await chat_db.close()


async def prune(args) -> None:
    items = await plan(args.compact_after_h, args.retention_days)
    print(f"{'APPLY' if args.apply else 'DRY RUN'}: {len(items)} thread(s) with rows to remove")
    total = {"checkpoints": 0, "blobs": 0, "writes": 0, "owner": 0}
    for strategy, thread_id, rows in items:
        print(f"  {LABELS[strategy]:8s} {thread_id}  " + "  ".join(f"{k}={v}" for k, v in rows.items()))
        for k, v in rows.items():
            total[k] += v
    print("  total    " + "  ".join(f"{k}={v}" for k, v in total.items()))
    if not args.apply:
        print("Nothing was deleted. Add --apply to delete.")
        return
    for strategy in ("delete", "keep_latest"):
        ids = [t for s, t, _ in items if s == strategy]
        if ids:
            await chat_db.prune_threads(ids, strategy)
            print(f"{LABELS[strategy]}: pruned {len(ids)} thread(s)")


def positive(raw: str) -> float:
    value = float(raw)
    if not value > 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return value


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="really delete (default: dry run)")
    ap.add_argument("--compact-after-h", type=positive, default=config.PRUNE_COMPACT_AFTER_H)
    ap.add_argument("--retention-days", type=positive, default=config.RETENTION_DAYS)
    sys.exit(asyncio.run(run(ap.parse_args())))


if __name__ == "__main__":
    main()
