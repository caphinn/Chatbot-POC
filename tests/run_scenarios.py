"""Scenario harness S1-S9 against a RUNNING server (/api/chat/stream). Records raw results as evidence (JSON + CSV).

Checks FLOW only (event order, llm_calls, fallback ids, cancellation, no cross-talk) -- not text/intent accuracy.
TTFT / latency here come from the MockLLM's SIMULATED delays: they prove the pipeline, not Qwen performance.

  # terminal 1:  python -m uvicorn gov_service.main:app --port 8081        (GOV_ENABLE_FAULTS=1 for S5b/S7)
  # terminal 2:  python run_app.py                                        (POC_ENABLE_FAULTS=1 for S5b/S7)
  python tests/run_scenarios.py [--base http://127.0.0.1:8000] [--faults] [--out reports/scenario_results]

POC_NOW must be the same in both server processes (the data's anchor date) -- see README.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import statistics
import sys
import time
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")


# ----------------------------------------------------------------------------- SSE client
async def stream_turn(client: httpx.AsyncClient, thread_id: str, text: str, *, role="manager", headers=None,
                      stop_after_tokens: int | None = None) -> dict:
    """POST /api/chat/stream, parse SSE incrementally. Returns events with arrival times (ms since request)."""
    request_id = uuid.uuid4().hex
    hdrs = {"X-Request-Id": request_id, **(headers or {})}
    events, tokens = [], 0
    t0 = time.perf_counter()
    ev, data = None, None
    async with client.stream("POST", "/api/chat/stream", json={"thread_id": thread_id, "text": text, "role": role},
                             headers=hdrs) as resp:
        resp.raise_for_status()
        async for line in resp.aiter_lines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())
            elif line == "" and ev is not None and data is not None:
                events.append({"event": ev, "data": data, "t_ms": round((time.perf_counter() - t0) * 1000, 1)})
                if ev == "token":
                    tokens += 1
                    if stop_after_tokens and tokens >= stop_after_tokens:
                        break                                   # leaving the context manager closes the connection
                ev, data = None, None
    total = round((time.perf_counter() - t0) * 1000, 1)
    tok = [e for e in events if e["event"] == "token"]
    done = next((e["data"] for e in events if e["event"] == "done"), None)
    fb = next((e["data"] for e in events if e["event"] == "fallback"), None)
    return {"request_id": request_id, "thread_id": thread_id, "events": events, "total_ms": total,
            "ttft_ms": tok[0]["t_ms"] if tok else None, "done": done, "fallback_id": fb["id"] if fb else None,
            "n_tokens": len(tok), "order": _order(events)}


def _order(events) -> list[str]:
    """['status','status','card','token*','done'] -- consecutive tokens collapsed."""
    out = []
    for e in events:
        n = e["event"] + (f":{e['data'].get('stage')}" if e["event"] == "status" else "")
        n = "token*" if e["event"] == "token" else n
        if not out or out[-1] != n:
            out.append(n)
    return out


# ----------------------------------------------------------------------------- scenarios
RESULTS: list[dict] = []


def record(sid: str, label: str, ok: bool, turn: dict | None, note: str = "") -> None:
    row = {"scenario": sid, "label": label, "ok": ok, "note": note}
    if turn:
        row.update(order=" > ".join(turn["order"]), llm_calls=(turn["done"] or {}).get("llm_calls"),
                   fallback=turn["fallback_id"], n_tokens=turn["n_tokens"], ttft_ms=turn["ttft_ms"],
                   total_ms=turn["total_ms"], request_id=turn["request_id"], degraded=(turn["done"] or {}).get("degraded"))
    RESULTS.append(row)
    print(f"[{'PASS' if ok else 'FAIL'}] {sid:5s} {label}  {row.get('order', '')}  calls={row.get('llm_calls')} {note}")


async def scenarios(client: httpx.AsyncClient, faults: bool):
    S = (await client.get("/api/scenarios")).json()
    flat = {i["id"]: i for g in S for i in g["items"]}
    txt = lambda sid: flat[sid]["text"]  # noqa: E731
    tid = lambda: uuid.uuid4().hex  # noqa: E731

    # S1 happy path
    t = await stream_turn(client, tid(), txt("UC-03"))
    first_tok = next((i for i, e in enumerate(t["events"]) if e["event"] == "token"), None)
    card = next((i for i, e in enumerate(t["events"]) if e["event"] == "card"), None)
    ok = (t["order"] == ["status:understanding", "status:fetching", "card", "token*", "done"]
          and card is not None and first_tok is not None and card < first_tok and t["done"]["llm_calls"] == 2)
    record("S1", "happy path UC-03", ok, t)

    # S2-S5 (fallback paths: a `fallback` event, no tokens)
    for sid, fb_id, label in [("S2", "FB-03", "missing params (asked in one message)"), ("S3", "FB-02", "ambiguous"),
                              ("S4", "FB-01", "out of domain")]:
        t = await stream_turn(client, tid(), txt(fb_id))       # scenario ids FB-01/02/03 share the fallback ids
        record(sid, label, t["fallback_id"] == fb_id and t["n_tokens"] == 0 and t["done"]["llm_calls"] == 1, t)
    t = await stream_turn(client, tid(), txt("FB-04a"))
    record("S5", "no data (unknown plate)", t["fallback_id"] == "FB-04" and t["n_tokens"] == 0 and t["done"]["llm_calls"] == 1, t)
    if faults:
        t = await stream_turn(client, tid(), txt("UC-01"), headers={"X-Poc-Gov-Fault": "empty"})
        record("S5b", "no data (X-Fault: empty)", t["fallback_id"] == "FB-04", t)

    # S6 two consecutive misses -> FB-05
    th = tid()
    await stream_turn(client, th, txt("FB-01"))
    t = await stream_turn(client, th, txt("FB-01"))
    record("S6", "2nd consecutive fallback -> FB-05", t["fallback_id"] == "FB-05", t)

    # S7 faults: <= 2 calls, lands on the FB path (or degrades), never hangs
    if faults:
        t = await stream_turn(client, tid(), txt("UC-01"), headers={"X-Poc-Fault": "call1_bad_json"})
        record("S7a", "call 1 bad JSON -> FB-02, no retry", t["fallback_id"] == "FB-02" and t["done"]["llm_calls"] == 1, t)
        t = await stream_turn(client, tid(), txt("UC-01"), headers={"X-Poc-Fault": "call1_timeout"})
        record("S7b", "call 1 timeout -> error event + FB-02", any(e["event"] == "error" for e in t["events"])
               and t["fallback_id"] == "FB-02" and t["done"]["llm_calls"] == 1, t)
        t = await stream_turn(client, tid(), txt("UC-01"), headers={"X-Poc-Fault": "call2_error"})
        record("S7c", "call 2 error -> card kept, template text, degraded", t["order"][-2:] == ["token*", "done"] and t["done"]["degraded"]
               and t["done"]["llm_calls"] == 2 and "card" in t["order"], t)
        t = await stream_turn(client, tid(), txt("UC-01"), headers={"X-Poc-Fault": "call2_timeout"})
        record("S7d", "call 2 stalls mid-stream -> degraded", t["done"] is not None and t["done"]["degraded"] and t["done"]["llm_calls"] == 2, t)
        t = await stream_turn(client, tid(), txt("UC-01"), headers={"X-Poc-Gov-Fault": "error500"})
        record("S7e", "Governed API 5xx -> FB-07, 1 call, no token, not counted in FB-05",
               t["fallback_id"] == "FB-07" and t["n_tokens"] == 0 and t["done"] is not None and t["done"]["llm_calls"] == 1
               and t["done"]["fail_count"] == 0, t)
        t = await stream_turn(client, tid(), txt("UC-01"), headers={"X-Poc-Gov-Fault": "timeout"})
        record("S7f", "Governed API timeout -> FB-07 in ~5s, 1 call", t["fallback_id"] == "FB-07" and t["done"] is not None
               and t["done"]["llm_calls"] == 1 and t["total_ms"] < 15000, t)

    # S8 client drops mid-stream; the thread must still work. Server log must show "cancelled" (check manually).
    th = tid()
    t = await stream_turn(client, th, txt("UC-03"), stop_after_tokens=3)
    await asyncio.sleep(1.0)
    t2 = await stream_turn(client, th, txt("UC-03"))
    record("S8", "client dropped after 3 tokens; next turn on same thread OK",
           t["done"] is None and t2["done"] is not None and t2["done"]["llm_calls"] == 2 and t2["order"][-1] == "done", t2,
           note="also grep the server log for 'CANCELLED' / 'cancelled'")

    # S9 five concurrent streams: no cross-talk, TTFT distribution
    texts = [txt("UC-01"), txt("UC-02"), txt("UC-03"), txt("UC-04"), txt("UC-05")]
    turns = await asyncio.gather(*[stream_turn(client, tid(), x) for x in texts])
    ok = all(t["done"] and t["done"]["trace_id"] == t["request_id"] and t["done"]["llm_calls"] == 2 for t in turns)
    tt = sorted(t["ttft_ms"] for t in turns if t["ttft_ms"] is not None)
    p50 = statistics.median(tt) if tt else None
    p95 = tt[min(len(tt) - 1, int(round(0.95 * (len(tt) - 1))))] if tt else None
    for i, t in enumerate(turns, 1):
        record(f"S9.{i}", "concurrent stream", bool(t["done"]) and t["done"]["trace_id"] == t["request_id"], t)
    record("S9", f"5 concurrent streams, no cross-talk; TTFT p50={p50}ms p95={p95}ms (simulated)", ok, None)


def save(out: str) -> None:
    base = Path(out)
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".json").write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")
    cols = ["scenario", "label", "ok", "order", "llm_calls", "fallback", "n_tokens", "ttft_ms", "total_ms", "degraded", "request_id", "note"]
    with base.with_suffix(".csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(RESULTS)
    print(f"saved {base.with_suffix('.json')} and {base.with_suffix('.csv')}")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--faults", action="store_true", help="also run S5b/S7 (servers need POC_ENABLE_FAULTS=1 / GOV_ENABLE_FAULTS=1)")
    ap.add_argument("--out", default="reports/scenario_results")
    a = ap.parse_args()
    async with httpx.AsyncClient(base_url=a.base, timeout=httpx.Timeout(60.0)) as client:
        await scenarios(client, a.faults)
    save(a.out)
    fails = sum(not r["ok"] for r in RESULTS)
    print("\nFAILED:", fails)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    asyncio.run(main())
