"""G1/G2 tests: LLM call counter + ceiling + failure rules.

  python tests/test_budget.py

Part A needs nothing running. Part B drives the real graph with a MemorySaver (no Postgres, no gov_service) but the
fallback texts use scenario examples, so MongoDB must be up and seeded.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
os.environ["GOVERNED_MODE"] = "inprocess"
os.environ["POC_ENABLE_FAULTS"] = "1"

from app import config  # noqa: E402
from app.llm import LLMBadOutput, LLMCallError, LLMTimeout, MockLLM  # noqa: E402
from app.llm_guard import LLMBudgetExceeded, LLMGuard, TurnBudget  # noqa: E402

config.MOCK_CALL1_MS = 0
config.MOCK_TOKEN_MS = 0
config.LLM_CALL1_TIMEOUT_S = 0.3
config.LLM_CALL2_TIMEOUT_S = 0.3
fails = 0


def check(name, cond):
    global fails
    fails += not cond
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def raises(exc, coro):
    try:
        await coro
    except exc:
        return True
    except Exception as e:  # noqa: BLE001
        print("   unexpected:", repr(e))
    return False


async def drain(agen):
    out = []
    async for c in agen:
        out.append(c)
    return out


DATA = {"score": 50.0, "level": "MEDIUM", "trips": 3, "trend": "flat"}
PERIOD = {"label": "7 วันที่ผ่านมา"}


async def part_a():
    b = TurnBudget(2)
    b.take("call1")
    b.take("call2")
    check("A1 third take() raises LLMBudgetExceeded", _sync_raises(b))
    check("A1 log has exactly the 2 allowed calls", b.log == ["call1", "call2"] and b.used == 2)

    g = LLMGuard(MockLLM())
    b = TurnBudget(2)
    check("A2 call1_bad_json -> LLMBadOutput", await raises(LLMBadOutput, g.call1(b, "x", {"fault": "call1_bad_json"})))
    check("A2 ...and it counted as 1 call (no retry)", b.used == 1)

    b = TurnBudget(2)
    check("A3 call1_timeout -> LLMTimeout", await raises(LLMTimeout, g.call1(b, "x", {"fault": "call1_timeout"})))
    check("A3 ...and it counted as 1 call (no retry)", b.used == 1)

    b = TurnBudget(2)
    check("A4 call2_error -> LLMCallError before any chunk", await raises(LLMCallError, drain(g.call2_stream(b, "risk_score", {}, PERIOD, DATA, {"fault": "call2_error"}))))
    b = TurnBudget(2)
    got = []

    async def stalled():
        async for c in g.call2_stream(b, "risk_score", {}, PERIOD, DATA, {"fault": "call2_timeout"}):
            got.append(c)

    check("A5 call2_timeout -> LLMTimeout mid-stream", await raises(LLMTimeout, stalled()))
    check("A5 ...after some chunks were already produced", len(got) == 2)

    b = TurnBudget(2)
    first = await g.call1(b, "รายงาน risk score ของทะเบียน 1กก-9999 ใน 7 วัน", {})
    await drain(g.call2_stream(b, "risk_score", first["parameters"], PERIOD, DATA, {}))
    check("A6 a node making a 3rd LLM call is stopped", await raises(LLMBudgetExceeded, g.call1(b, "again", {})))
    check("A6 ...and the log still shows only 2 calls", b.used == 2)


def _sync_raises(b):
    try:
        b.take("call3")
    except LLMBudgetExceeded:
        return True
    return False


async def turn(tid, text, fault=None):
    from app import graph
    events, final = [], None
    async for name, data in graph.turn_events(tid, text, fault=fault):
        if name == "_final":
            final = data
        else:
            events.append((name, data))
    return events, final


async def part_b():
    from langgraph.checkpoint.memory import MemorySaver
    from app import graph

    graph.GRAPH = graph.build_graph(MemorySaver())

    ev, fin = await turn(uuid.uuid4().hex, "risk score คืออะไร คำนวณยังไง")
    names = [n for n, _ in ev]
    check("B1 glossary: status -> fallback -> done, 1 LLM call", names == ["status", "fallback", "done"] and fin["llm_calls"] == 1)

    ev, fin = await turn(uuid.uuid4().hex, "รายงาน risk score ของทะเบียน 1กก-9999 ใน 7 วัน", fault="call1_bad_json")
    check("B2 call1_bad_json -> FB-02, 1 call, no retry", fin["fallback"]["id"] == "FB-02" and fin["llm_calls"] == 1)
    check("B2 trace says llm_error:bad_json", any(t["detail"].get("llm_error") == "llm_error:bad_json"
                                                  for t in fin["trace"] if isinstance(t["detail"], dict)))

    ev, fin = await turn(uuid.uuid4().hex, "รายงาน risk score ของทะเบียน 1กก-9999 ใน 7 วัน", fault="call1_timeout")
    check("B3 call1_timeout -> error event (non-fatal) + FB-02, 1 call",
          any(n == "error" and d["code"] == "LLM_TIMEOUT" for n, d in ev) and fin["fallback"]["id"] == "FB-02" and fin["llm_calls"] == 1)

    # a node that (wrongly) tries 3 calls must be stopped by the counter, not by the graph shape
    real = graph.guard.call1

    async def greedy(budget, text, ctx):
        await real(budget, text, ctx)
        await real(budget, text, ctx)
        return await real(budget, text, ctx)

    graph.guard.call1 = greedy
    try:
        ev, fin = await turn(uuid.uuid4().hex, "risk score คืออะไร คำนวณยังไง")
    finally:
        graph.guard.call1 = real
    check("B4 greedy node: 3rd call blocked, llm_calls stays <= 2", fin["llm_calls"] <= 2 and fin["llm_call_log"] == ["call1", "call1"])
    check("B4 ...falls to FB path (FB-02)", fin["fallback"]["id"] == "FB-02")


async def main():
    await part_a()
    try:
        await part_b()
    except Exception as e:  # noqa: BLE001
        global fails
        fails += 1
        print(f"[FAIL] part B could not run (MongoDB seeded / langgraph installed?): {e!r}")


asyncio.run(main())
print("\nFAILED:", fails)
sys.exit(1 if fails else 0)
