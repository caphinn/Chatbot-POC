"""Memory across turns (plan §5.8, M1-M15). Flow only: MockLLM, so nothing here says anything about model accuracy.

  python tests/test_memory.py
"""
from __future__ import annotations

import asyncio

import _env
from _env import check, state, tid

import httpx  # noqa: E402

from app import chat_db, config, governed_client, graph, memory, thread_lock  # noqa: E402
from app.governed_api import get_mongo_db  # noqa: E402
from app.governed_client import GovernedUnavailable  # noqa: E402
from app.main import app  # noqa: E402
from app.scenarios import examples, sample_context  # noqa: E402

EX = examples()
P = sample_context()["plate"]
P2 = next(p for p in sorted(get_mongo_db().driver_trip_histories.distinct("license_plate")) if p != P)
RANK = EX["driver_ranking"]
OOD = "วันนี้อากาศเป็นไงบ้าง"
GLOSSARY = "risk score คืออะไร คำนวณยังไง"
SPEEDING = f"ทะเบียน {P} ขับเร็วเกินกำหนดกี่ครั้งใน 7 วันที่ผ่านมา"
SLOTS = ("last_tool", "last_plate", "last_driver", "last_time", "last_event_type", "last_ranking", "slots_role")


async def ask(t, text, role="manager"):
    reply = await graph.chat_json(t, text, role)
    return reply, await state(t)


def params(st):
    return st["tool_call"]["parameters"]


def fb(reply):
    return (reply.get("fallback") or {}).get("id")


def slots(st):
    return {k: st.get(k) for k in SLOTS}


async def follow_ups():
    t = tid()
    _, s1 = await ask(t, EX["risk_score"])
    r, s2 = await ask(t, "แล้วประวัติเตือนของคันเดิมล่ะ")
    check("M1 'คันเดิม' -> warning_history, same plate and time", s2["tool_call"]["tool_name"] == "warning_history"
          and params(s2)["license_plate"] == P and params(s2)["relative_time"] == s1["last_time"])
    check("M1 ...last_tool updated", s2["last_tool"] == "warning_history")
    check("M1 ...the trace says which slot each value came from", any(
        isinstance(x["detail"], dict) and x["detail"].get("inherited", {}).get("license_plate") == "last_plate"
        for x in r["trace"]))

    t = tid()
    _, s1 = await ask(t, SPEEDING)
    r, s2 = await ask(t, "แล้ว 30 วันล่ะ")
    check("M2 'แล้ว 30 วันล่ะ' -> event_log, same plate, SPEEDING, new time", s1["last_event_type"] == "SPEEDING"
          and s2["tool_call"]["tool_name"] == "event_log" and params(s2)["license_plate"] == P
          and params(s2)["event_type"] == "SPEEDING" and params(s2)["relative_time"] == "30 วันล่าสุด"
          and r["component"]["type"] == "event_log" and r["llm_calls"] == 2)

    t = tid()
    _, s1 = await ask(t, RANK)
    check("M3 ranking clears the single-entity slots and records the role",
          s1["last_plate"] is None and s1["last_driver"] is None and s1["slots_role"] == "manager")
    _, s2 = await ask(t, "อันดับ 3 มีปัญหาอะไรบ้าง")
    third = s1["last_ranking"][2]["driver_name"]
    check("M3 'อันดับ 3' -> the third driver (not the first), time inherited", params(s2)["driver_name"] == third
          and params(s2)["relative_time"] == s1["last_time"] and s2["last_driver"] == third)

    t = tid()
    await ask(t, RANK)
    r, s = await ask(t, "อันดับ 1 มีปัญหาอะไรบ้าง", role="viewer")
    check("M4 viewer cannot resolve a manager's ranking -> FB-03 'ยังไม่มี leaderboard'", fb(r) == "FB-03"
          and "ยังไม่มี leaderboard" in r["text"] and "driver_name" not in params(s))

    t = tid()
    r, s1 = await ask(t, "ดู risk score ใน 7 วันล่าสุด")
    check("M5 FB-03 remembers the pending tool", fb(r) == "FB-03"
          and s1["pending_tool"] == {"tool": "risk_score", "params": {"relative_time": "7 วันล่าสุด"},
                                     "missing": ["identity"]})
    r, s2 = await ask(t, P)
    check("M5 a bare plate then runs risk_score; pending cleared, fail_count 0", r["component"]["type"] == "stat_tile"
          and s2["pending_tool"] is None and s2["fail_count"] == 0 and params(s2)["relative_time"] == "7 วันล่าสุด")

    t = tid()
    await ask(t, "ดู risk score ใน 7 วันล่าสุด")
    r, s = await ask(t, OOD)
    check("M5b an unrelated message drops pending_tool (DEC-03)", s["pending_tool"] is None and fb(r) == "FB-05")
    r, _ = await ask(t, P)
    check("M5b ...so a later bare plate is not treated as the answer", r["component"] is None and fb(r) == "FB-01")

    t = tid()
    _, s1 = await ask(t, EX["risk_score"])
    _, s2 = await ask(t, f"ไม่ใช่ ทะเบียน {P2}")
    check("M6 correction keeps tool and time, replaces the plate", s2["tool_call"]["tool_name"] == "risk_score"
          and params(s2)["license_plate"] == P2 and params(s2)["relative_time"] == s1["last_time"]
          and s2["last_plate"] == P2)

    t = tid()
    await ask(t, EX["risk_score"])
    await ask(t, RANK)
    r, s = await ask(t, "ประวัติเตือนของคันเดิม")
    check("M7 'คันเดิม' after a ranking -> FB-03, the old plate is NOT reused",
          fb(r) == "FB-03" and "license_plate" not in params(s))

    t = tid()
    _, s1 = await ask(t, EX["risk_score"])
    _, s2 = await ask(t, GLOSSARY)
    check("M8 a glossary question leaves the slots alone", slots(s2) == slots(s1))
    _, s3 = await ask(t, "แล้วเมื่อวานล่ะ")
    check("M8 ...and the follow-up still uses the earlier tool/plate", s3["tool_call"]["tool_name"] == "risk_score"
          and params(s3)["license_plate"] == P and params(s3)["relative_time"] == "เมื่อวาน")

    t = tid()
    _, s1 = await ask(t, EX["risk_score"])
    await ask(t, OOD)
    r, s2 = await ask(t, OOD)
    check("M9 two fallbacks -> Defer, slots intact", fb(r) == "FB-05" and slots(s2) == slots(s1))
    r, s3 = await ask(t, "ประวัติเตือนของคันเดิม")
    check("M9 ...and the next normal question works with fail_count 0", s3["fail_count"] == 0
          and params(s3)["license_plate"] == P)

    a, b = tid(), tid()
    await asyncio.gather(ask(a, EX["risk_score"]), ask(b, examples(P2)["warning_history"]))
    sa, sb = await state(a), await state(b)
    check("M10 two threads at once: slots and messages do not mix", sa["last_plate"] == P and sb["last_plate"] == P2
          and P2 not in str(sa["messages"]) and P not in sb["messages"][0]["content"])

    await graph.reset(a)
    r, s = await ask(a, "ประวัติเตือนของคันเดิม")
    check("M11 after reset 'คันเดิม' has no slot -> FB-03", fb(r) == "FB-03" and not s.get("last_plate")
          and len(s["messages"]) == 2)


async def llm_vs_slot():
    """DEC-20: an entity the LLM produced (e.g. from history) that the user did not type loses to the slot."""
    t = tid()
    await ask(t, EX["risk_score"])
    real = graph.guard.llm.extract_intent

    async def wrong_car(text, ctx):
        return {"tool_name": "warning_history", "parameters": {"license_plate": P2}, "confidence": 0.9}

    graph.guard.llm.extract_intent = wrong_car
    try:
        r, s = await ask(t, "ประวัติเตือนของคันเดิม")
    finally:
        graph.guard.llm.extract_intent = real
    check("DEC-20 the slot wins and the difference is traced", params(s)["license_plate"] == P and any(
        isinstance(x["detail"], dict) and x["detail"].get("llm_vs_slot") for x in r["trace"]))


async def messages_tests():
    seen = []
    real, real2 = graph.guard.llm.extract_intent, graph.guard.llm.synthesize_stream
    call2_ctx = []

    async def spy(text, ctx):
        seen.append(ctx)
        return await real(text, ctx)

    def spy2(tool, p, period, data, context=None):
        call2_ctx.append(context or {})
        return real2(tool, p, period, data, context)

    graph.guard.llm.extract_intent, graph.guard.llm.synthesize_stream = spy, spy2
    try:
        t = tid()
        r1, _ = await ask(t, EX["risk_score"])
        r2, s = await ask(t, GLOSSARY)
        m = s["messages"]
        check("M12 2 turns -> 4 messages alternating, only role/content/kind", [x["role"] for x in m] ==
              ["user", "assistant"] * 2 and all(set(x) == {"role", "content", "kind"} for x in m)
              and all(isinstance(x["content"], str) and not x["content"].lstrip().startswith("{") for x in m))
        check("M12 assistant content is the final reply.text", m[1]["content"] == r1["text"]
              and m[3]["content"] == r2["text"][:config.MEMORY_MAX_CHARS])
        check("M12 call 1 got the previous pair as history", seen[1]["history"] == [
            {"role": x["role"], "content": x["content"]} for x in m[:2]] and seen[0]["history"] == [])
        check("M12 call 2 got no history", call2_ctx and all("history" not in c for c in call2_ctx))
        for _ in range(4):
            _, s = await ask(t, GLOSSARY)
        check("M12 capped at 2 x MEMORY_MAX_TURNS, whole pairs",
              [x["role"] for x in s["messages"]] == ["user", "assistant"] * config.MEMORY_MAX_TURNS)

        t = tid()
        _, s = await ask(t, f"รายงาน risk score ของทะเบียน {P}'; DROP TABLE driver_events; -- ใน 52 วันล่าสุด")
        check("M12 rejected input is stored as a placeholder", s["messages"][0]["content"] == memory.REJECTED_PLACEHOLDER
              and s["messages"][0]["kind"] == "GR-01")
        _, s = await ask(tid(), RANK, role="viewer")      # own thread: a 2nd rejection in a row would be FB-05
        check("M12 ...also for an RBAC rejection", s["messages"][0]["content"] == memory.REJECTED_PLACEHOLDER
              and s["messages"][0]["kind"] == "GR-02")

        limit, config.MEMORY_MAX_CHARS = config.MEMORY_MAX_CHARS, 30
        try:
            t = tid()
            _, s = await ask(t, GLOSSARY + " " + "ก" * 60)
            await ask(t, GLOSSARY)
            hist = seen[-1]["history"]
        finally:
            config.MEMORY_MAX_CHARS = limit
        check("M12 long messages are cut in the state and in ctx.history",
              all(len(x["content"]) <= 30 and x["content"].endswith("…") for x in s["messages"])
              and all(len(x["content"]) <= 30 for x in hist))

        t = tid()
        await ask(t, RANK)
        await ask(t, GLOSSARY, role="viewer")
        check("M4 call 1 of a viewer does not receive the manager's ranking", seen[-1]["last_ranking"] is None)
    finally:
        graph.guard.llm.extract_intent, graph.guard.llm.synthesize_stream = real, real2


async def survives_restart_and_prune():
    t = tid()
    _, s1 = await ask(t, EX["risk_score"])
    await graph.shutdown()
    await graph.startup()
    _, s2 = await ask(t, "แล้วประวัติเตือนของคันเดิมล่ะ")
    check("M13 slots and messages survive a restart", params(s2)["license_plate"] == P and len(s2["messages"]) == 4
          and s2["messages"][:2] == s1["messages"])
    await chat_db.prune_threads([t], "keep_latest")
    _, s3 = await ask(t, "แล้วเมื่อวานล่ะ")
    check("M13 ...and a keep_latest prune", s3["tool_call"]["tool_name"] == "warning_history"
          and params(s3)["license_plate"] == P and len(s3["messages"]) == 6)


async def every_path():
    async def one(label, text, expect_fb, role="manager", thread=None, pairs=1):
        t = thread or tid()
        r, s = await ask(t, text, role)
        check(f"M14 {label}: ends with one [user, assistant] pair, llm_calls <= 2",
              fb(r) == expect_fb and len(s["messages"]) == 2 * pairs
              and s["messages"][-1]["content"] == memory.clip_text(r["text"]) and r["llm_calls"] <= 2)
        return t

    await one("synthesize", EX["risk_score"], None)
    t = await one("fb_out_of_domain", OOD, "FB-01")
    await one("fb_defer", OOD, "FB-05", thread=t, pairs=2)
    await one("fb_ambiguous", f"ดูข้อมูลคนขับทะเบียน {P} หน่อย", "FB-02")
    await one("fb_missing", "รายงาน risk score ให้หน่อย", "FB-03")
    await one("fb_no_data", "รายงาน risk score ของทะเบียน 9ขข-0000 ใน 52 วันล่าสุด", "FB-04")
    await one("fb_rejected (invalid)", "รายงาน risk score ของทะเบียน 12345 ใน 52 วันล่าสุด", "GR-01")
    await one("fb_rejected (forbidden)", RANK, "GR-02", role="viewer")
    await one("fb_no_such_data", f"ทะเบียน {P} ใช้โทรศัพท์มือถือกี่ครั้งใน 7 วันที่ผ่านมา", "FB-06")
    await one("glossary", GLOSSARY, None)
    real = governed_client.call_tool

    async def down(*a, **k):
        raise GovernedUnavailable("simulated outage")

    governed_client.call_tool = down
    try:
        await one("fb_unavailable", EX["risk_score"], "FB-07")
    finally:
        governed_client.call_tool = real


async def locking():
    config.MOCK_CALL1_MS = 700
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=60) as c:
            body = lambda t: {"thread_id": t, "text": EX["risk_score"]}  # noqa: E731
            t, other = tid(), tid()
            first = asyncio.create_task(c.post("/api/chat", json=body(t)))
            await asyncio.sleep(0.3)
            busy = await asyncio.gather(c.post("/api/chat", json=body(t)), c.post("/api/chat/stream", json=body(t)),
                                        c.post("/api/reset", json={"thread_id": t}),
                                        c.post("/api/chat", json=body(other)))
            r = await first
            check("M15 while a turn runs, chat / stream / reset on that thread get 409 THREAD_BUSY",
                  [x.status_code for x in busy[:3]] == [409] * 3 and busy[0].json()["error"]["code"] == "THREAD_BUSY")
            check("M15 ...another thread is not blocked", busy[3].status_code == 200)
            s = await state(t)
            check("M15 ...the first turn succeeds and its state is intact", r.status_code == 200
                  and len(s["messages"]) == 2 and s["last_plate"] == P)
            check("M15 ...and the lock is released afterwards", not thread_lock.is_busy(t))

            r = await c.post("/api/chat/stream", json=body(t))
            check("M15 the lock is released after a finished stream", r.status_code == 200 and "done" in r.text
                  and not thread_lock.is_busy(t))

            real = graph.chat_json

            async def fail(**_):
                raise graph.TurnFailed("INTERNAL_ERROR", "simulated")

            graph.chat_json = fail
            try:
                r = await c.post("/api/chat", json=body(t))
            finally:
                graph.chat_json = real
            check("M15 the lock is released when the turn fails", r.status_code == 503 and not thread_lock.is_busy(t))
    finally:
        config.MOCK_CALL1_MS = 0


async def main():
    await graph.startup()
    try:
        await follow_ups()
        await llm_vs_slot()
        await messages_tests()
        await survives_restart_and_prune()
        await every_path()
        await locking()
    finally:
        await graph.shutdown()


asyncio.run(main())
_env.done()
