"""Reset + prune tests (plan §2, P1-P7) against a real Postgres.

  python tests/test_prune.py
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from importlib.metadata import version

import _env
from _env import check, rows, state, tid

from app import chat_db, config, graph  # noqa: E402
from app.scenarios import examples, sample_context  # noqa: E402

EMPTY = {"checkpoints": 0, "checkpoint_blobs": 0, "checkpoint_writes": 0}


async def ask(thread_id: str, text: str) -> dict:
    return await graph.chat_json(thread_id, text)


async def orphan_blobs(thread_id: str) -> int:
    async with chat_db._pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) AS n FROM checkpoint_blobs b WHERE b.thread_id = %s AND NOT EXISTS ("
            " SELECT 1 FROM checkpoints c WHERE c.thread_id = b.thread_id AND c.checkpoint_ns = b.checkpoint_ns"
            " AND c.checkpoint->'channel_versions'->>b.channel = b.version)", (thread_id,))
        return (await cur.fetchone())["n"]


async def three_turns() -> str:
    t = tid()
    ex = examples()
    await ask(t, ex["driver_ranking"])
    await ask(t, ex["risk_score"])
    await ask(t, "วันนี้อากาศเป็นไงบ้าง")      # one fallback -> fail_count = 1
    return t


async def reset_tests():
    a, b = await three_turns(), tid()
    await ask(b, examples()["risk_score"])
    before_b = await rows(b)
    await graph.reset(a)
    check("R1 reset removes all rows of A from the 3 tables", await rows(a) == EMPTY)
    check("R1 ...and leaves B untouched", await rows(b) == before_b and before_b["checkpoints"] > 0)
    await ask(a, "วันนี้อากาศเป็นไงบ้าง")
    st = await state(a)
    check("R1 a new turn on A starts from an empty state", st["fail_count"] == 1 and not st.get("last_tool")
          and len(st["messages"]) == 2)

    real = chat_db._saver.adelete_thread

    async def broken(_):
        raise RuntimeError("boom")

    chat_db._saver.adelete_thread = broken
    try:
        await graph.reset(a)
        raised = False
    except RuntimeError:
        raised = True
    finally:
        chat_db._saver.adelete_thread = real
    check("R2 a failed delete is raised to the caller, not swallowed", raised)


async def prune_tests():
    other = await three_turns()
    other_rows = await rows(other)

    a = await three_turns()
    await ask(a, examples()["driver_ranking"])
    await ask(a, "วันนี้อากาศเป็นไงบ้าง")
    before, st0 = await rows(a), await state(a)
    preview = (await chat_db.preview_prune([a], "keep_latest"))[a]
    await chat_db.prune_threads([a], "keep_latest")
    after, st1 = await rows(a), await state(a)
    check("P1 keep_latest leaves exactly 1 checkpoint", before["checkpoints"] > 3 and after["checkpoints"] == 1)
    check("P1 ...and no blob that no checkpoint references", await orphan_blobs(a) == 0)
    check("P1 ...fail_count / last_ranking / last_time survive", st1["fail_count"] == 1 and st1["last_ranking"]
          and st1["last_time"] == st0["last_time"])
    check("P1 ...slots and messages survive unchanged", all(st1.get(k) == st0.get(k) for k in
                                                            ("last_tool", "last_plate", "slots_role", "messages")))
    check("P1 the dry-run preview equals what was really removed",
          [preview[k] for k in ("checkpoints", "blobs", "writes")] == [before[k] - after[k] for k in before])
    check("P4 another thread's rows are unchanged", await rows(other) == other_rows)

    r = await ask(a, "อันดับ 1 มีปัญหาอะไรบ้าง")
    check("P2 the next turn works and 'อันดับ 1' still resolves", r["component"]["type"] == "event_log"
          and r["component"]["params"]["driver_name"] == st0["last_ranking"][0]["driver_name"])

    await chat_db.prune_threads([a], "keep_latest")
    once = await rows(a)
    await chat_db.prune_threads([a], "keep_latest")
    check("P6 pruning twice in a row is harmless", await rows(a) == once)

    await chat_db.prune_threads([a], "delete")
    check("P5 delete leaves 0 rows in the 3 tables", await rows(a) == EMPTY)
    async with chat_db._pool.connection() as conn:
        await conn.execute("INSERT INTO thread_owner (thread_id, user_id) VALUES (%s, 'u') ON CONFLICT DO NOTHING", (a,))
        await chat_db.prune_threads([a], "delete")
        cur = await conn.execute("SELECT count(*) AS n FROM thread_owner WHERE thread_id = %s", (a,))
        check("P5 ...and removes the thread_owner row", (await cur.fetchone())["n"] == 0)
    await ask(a, "วันนี้อากาศเป็นไงบ้าง")
    st = await state(a)
    check("P5 ...and the next turn starts from an empty state", st["fail_count"] == 1 and len(st["messages"]) == 2)

    try:
        await chat_db.prune_threads(a, "keep_latest")
        type_error = False
    except TypeError:
        type_error = True
    check("P7 a single string raises TypeError", type_error)
    snapshot = await rows(other)
    await chat_db.prune_threads([], "keep_latest")
    await chat_db.prune_threads([], "delete")
    check("P7 an empty list does nothing", await rows(other) == snapshot)


async def concurrent_prune_test(rounds: int = 12):
    """P3: prune the SAME thread again and again while a turn is running on it."""
    config.MOCK_CALL1_MS, config.MOCK_TOKEN_MS = 120, 5
    ex = examples()
    t = tid()
    await ask(t, ex["driver_ranking"])
    ok, prunes = 0, 0
    try:
        for i in range(rounds):
            turn = asyncio.create_task(ask(t, ex["risk_score"]))
            await asyncio.sleep(0.02 * (i % 5))
            while not turn.done():
                await chat_db.prune_threads([t], "keep_latest")
                prunes += 1
                await asyncio.sleep(0.01)
            r, st = turn.result(), await state(t)
            expected = 2 * min(i + 2, config.MEMORY_MAX_TURNS)
            ok += (r["component"]["type"] == "stat_tile" and bool(r["text"]) and st["last_tool"] == "risk_score"
                   and st["last_plate"] == sample_context()["plate"] and bool(st["last_ranking"])
                   and len(st["messages"]) == expected)
    finally:
        config.MOCK_CALL1_MS, config.MOCK_TOKEN_MS = 0, 0
    check(f"P3 {ok}/{rounds} turns correct and consistent while pruned concurrently ({prunes} prunes)", ok == rounds)


async def retry_test():
    from psycopg import errors

    real, calls = chat_db._saver.aprune, []

    async def flaky(ids, *, strategy):
        calls.append(1)
        if len(calls) == 1:
            raise errors.SerializationFailure("simulated")
        await real(ids, strategy=strategy)

    t = await three_turns()
    chat_db._saver.aprune = flaky
    try:
        await chat_db.prune_threads([t], "keep_latest")
    finally:
        chat_db._saver.aprune = real
    check("P8 one SerializationFailure is retried once", len(calls) == 2 and (await rows(t))["checkpoints"] == 1)


async def age(thread_id: str):
    """Make a test thread look idle since the year 2000, so the CLI thresholds below cannot match anything else."""
    async with chat_db._pool.connection() as conn:
        await conn.execute("UPDATE checkpoints SET checkpoint = jsonb_set(checkpoint, '{ts}', %s) WHERE thread_id = %s",
                           ('"2000-01-01T00:00:00+00:00"', thread_id))
        await conn.execute("UPDATE thread_owner SET last_seen_at = '2000-01-01' WHERE thread_id = %s", (thread_id,))


def cli(*args) -> str:
    p = subprocess.run([sys.executable, str(_env.ROOT / "scripts" / "prune_checkpoints.py"), *args],
                       capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return p.stdout + p.stderr


async def cli_test():
    idle, active = await three_turns(), await three_turns()
    await chat_db.ensure_thread(idle, "poc-user")
    await age(idle)
    before, active_rows = await rows(idle), await rows(active)
    far = "175000"       # hours, about 20 years
    dry = await asyncio.to_thread(cli, "--compact-after-h", far)
    check("C1 CLI dry run lists the idle thread only, and deletes nothing",
          idle in dry and active not in dry and "DRY RUN" in dry and await rows(idle) == before)
    out = await asyncio.to_thread(cli, "--compact-after-h", far, "--apply")
    check("C2 --apply compacts the idle thread and leaves the active one",
          "APPLY" in out and (await rows(idle))["checkpoints"] == 1 and await rows(active) == active_rows)
    again = await asyncio.to_thread(cli, "--compact-after-h", far, "--apply")
    check("C3 running again is not an error and has nothing left to do", "0 thread(s)" in again)
    await age(idle)
    out = await asyncio.to_thread(cli, "--retention-days", "7300", "--apply")
    check("C4 --retention-days deletes the idle thread completely", "expire" in out and await rows(idle) == EMPTY
          and await rows(active) == active_rows)
    async with chat_db._pool.connection() as conn:
        await conn.execute("SELECT pg_advisory_lock(%s)", (0x1D7EA_0001,))
        try:
            busy = await asyncio.to_thread(cli, "--retention-days", "7300")
        finally:
            await conn.execute("SELECT pg_advisory_unlock(%s)", (0x1D7EA_0001,))
    check("C5 a second concurrent prune is refused", "another prune is already running" in busy)
    check("C6 with no threshold set the CLI does nothing", "Nothing to do" in await asyncio.to_thread(cli))


async def main():
    print(f"langgraph-checkpoint-postgres {version('langgraph-checkpoint-postgres')}")
    await graph.startup()
    try:
        await reset_tests()
        await prune_tests()
        await concurrent_prune_test()
        await retry_test()
        await cli_test()
    finally:
        await graph.shutdown()


asyncio.run(main())
_env.done()
