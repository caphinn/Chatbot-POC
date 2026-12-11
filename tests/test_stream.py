"""G3 test: SSE event contract + cancellation against a RUNNING server (see run_scenarios.py for the full S1-S9 run).

  python tests/test_stream.py [--base http://127.0.0.1:8000]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app.events import parse_sse, sse  # noqa: E402
from run_scenarios import stream_turn  # noqa: E402

fails = 0


def check(name, cond):
    global fails
    fails += not cond
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def main(base: str):
    # wire format round-trip (no server needed)
    raw = sse("token", {"delta": "สวัสดี"}) + sse("done", {"llm_calls": 2})
    check("sse()/parse_sse() round-trip keeps Thai text", parse_sse(raw) == [("token", {"delta": "สวัสดี"}), ("done", {"llm_calls": 2})])

    async with httpx.AsyncClient(base_url=base, timeout=60) as c:
        flat = {i["id"]: i for g in (await c.get("/api/scenarios")).json() for i in g["items"]}
        t = await stream_turn(c, uuid.uuid4().hex, flat["UC-03"]["text"])
        check("S1 order: status > status > card > token* > done", t["order"] == ["status:understanding", "status:fetching", "card", "token*", "done"])
        check("S1 card arrives before the first token", t["events"][2]["event"] == "card" and t["ttft_ms"] > t["events"][2]["t_ms"])
        check("S1 tokens arrive spread out (not one buffered blob)", t["n_tokens"] > 3 and t["total_ms"] - t["ttft_ms"] > 100)
        check("S1 done has llm_calls == 2 and trace_id", t["done"]["llm_calls"] == 2 and t["done"]["trace_id"] == t["request_id"])

        t = await stream_turn(c, uuid.uuid4().hex, flat["FB-01"]["text"])
        check("FB-01 path: fallback event, no token, 1 LLM call", t["fallback_id"] == "FB-01" and t["n_tokens"] == 0 and t["done"]["llm_calls"] == 1)

        th = uuid.uuid4().hex
        t = await stream_turn(c, th, flat["UC-03"]["text"], stop_after_tokens=3)
        check("S8 client dropped after 3 tokens (no done received)", t["done"] is None and t["n_tokens"] == 3)
        await asyncio.sleep(1.0)
        t2 = await stream_turn(c, th, flat["UC-03"]["text"])
        check("S8 same thread works on the next turn", t2["order"][-1] == "done" and t2["done"]["llm_calls"] == 2)
        print("      (also confirm the server log printed 'CANCELLED' for the dropped turn)")

        r = await c.post("/api/chat", json={"thread_id": uuid.uuid4().hex, "text": flat["UC-03"]["text"]})
        j = r.json()
        check("POST /api/chat still returns the one-shot reply (assembled from the stream)",
              r.status_code == 200 and j["text"] and j["component"]["type"] == "event_log" and j["llm_calls"] == 2)


ap = argparse.ArgumentParser()
ap.add_argument("--base", default="http://127.0.0.1:8000")
asyncio.run(main(ap.parse_args().base))
print("\nFAILED:", fails)
sys.exit(1 if fails else 0)
