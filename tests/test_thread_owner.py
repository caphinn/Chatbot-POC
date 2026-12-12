"""Thread ownership + id validation on the HTTP API (plan §3), against a real Postgres. No server needed (ASGI).

  python tests/test_thread_owner.py
"""
from __future__ import annotations

import asyncio
import uuid

import _env
from _env import check, rows, state, tid

import httpx  # noqa: E402

from app import chat_db, graph  # noqa: E402
from app.main import app  # noqa: E402
from app.scenarios import examples  # noqa: E402

A, B = "poc-user", "poc-user-2"


async def main():
    await graph.startup()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=60) as c:
            await run(c)
    finally:
        await graph.shutdown()


async def run(c: httpx.AsyncClient):
    q = examples()["risk_score"]

    def chat(t, user, path="/api/chat", text=q):
        return c.post(path, json={"thread_id": t, "text": text, "user_id": user})

    t = tid()
    check("A creates a thread", (await chat(t, A)).status_code == 200)
    before, st = await rows(t), await state(t)
    for name, coro in [("chat", chat(t, B)), ("stream", chat(t, B, "/api/chat/stream")),
                       ("reset", c.post("/api/reset", json={"thread_id": t, "user_id": B}))]:
        r = await coro
        check(f"B -> {name} on A's thread is 403 THREAD_FORBIDDEN",
              r.status_code == 403 and r.json()["error"]["code"] == "THREAD_FORBIDDEN")
    check("...and B's calls wrote nothing to the checkpoints", await rows(t) == before and await state(t) == st)

    r = await chat(t, A, text="แล้วเมื่อวานล่ะ")
    check("A's second turn works with the state carried over",
          r.status_code == 200 and (await state(t))["tool_call"]["parameters"]["relative_time"] == "เมื่อวาน")

    hexid = uuid.uuid4().hex
    check("a UUID without hyphens is accepted", (await chat(hexid, A)).status_code == 200)
    for label, bad in [("not a UUID", "demo-1"), ("longer than 255", "a" * 256), ("empty", ""),
                       ("UUID with a trailing newline", tid() + "\n")]:
        codes = {(await chat(bad, A)).status_code, (await chat(bad, A, "/api/chat/stream")).status_code,
                 (await c.post("/api/reset", json={"thread_id": bad})).status_code}
        check(f"thread_id {label} -> 422 on all three endpoints", codes == {422})

    for i in range(10):
        new = tid()
        r1, r2 = await asyncio.gather(chat(new, A), chat(new, B))
        if sorted([r1.status_code, r2.status_code]) != [200, 403]:
            check(f"race round {i}: exactly one winner (got {r1.status_code}, {r2.status_code})", False)
            break
    else:
        check("two users racing on the same new id: exactly one winner (10 rounds)", True)

    from psycopg import OperationalError

    real_ensure = chat_db.ensure_thread

    async def db_down(*_):
        raise OperationalError("simulated outage")

    chat_db.ensure_thread = db_down
    try:
        j, s = await chat(tid(), A), await chat(tid(), A, "/api/chat/stream")
    finally:
        chat_db.ensure_thread = real_ensure
    check("state store down -> chat 503 STATE_UNAVAILABLE", j.status_code == 503
          and j.json()["error"]["code"] == "STATE_UNAVAILABLE")
    check("state store down -> stream keeps status / error / done", s.status_code == 200 and all(
        x in s.text for x in ("event: status", "event: error", "STATE_UNAVAILABLE", "event: done")))

    real = chat_db._saver.adelete_thread

    async def broken(_):
        raise RuntimeError("boom")

    chat_db._saver.adelete_thread = broken
    try:
        r = await c.post("/api/reset", json={"thread_id": t, "user_id": A})
    finally:
        chat_db._saver.adelete_thread = real
    check("failed reset -> 500 {ok: false, error}", r.status_code == 500 and r.json()["ok"] is False
          and r.json()["error"]["code"] == "RESET_FAILED")
    r = await c.post("/api/reset", json={"thread_id": t, "user_id": A})
    check("the owner can retry the reset (lock was released)", r.status_code == 200 and r.json() == {"ok": True}
          and (await rows(t))["checkpoints"] == 0)
    check("after reset the owner row is gone too (the id can be claimed again)", (await chat(t, B)).status_code == 200)


asyncio.run(main())
_env.done()
