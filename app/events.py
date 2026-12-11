"""SSE event contract (A.1 §R-L3-6): status -> card -> token -> done, plus fallback / error.

  event     when                                   payload
  status    understanding / fetching               {stage: "understanding"|"fetching", tool?}
  card      Governed API answered (BEFORE call 2)  {component, chips, use_case?}
  token     call 2 streams                         {delta}
  fallback  FB / GR / glossary path (no call 2)    {id, text, component?, chips}
  error     user-visible error                     {code, text}
  done      end of turn                            {trace_id, llm_calls, fail_count, degraded?}

Internally `graph.turn_events()` yields `(name, data)` tuples; names starting with "_" are internal (never sent).
"""
from __future__ import annotations

import json

EVENT_NAMES = ("status", "card", "token", "fallback", "error", "done")


def sse(event: str, data: dict) -> str:
    """Wire format: `event: token\\ndata: {"delta":"..."}\\n\\n` (used by tests / the relay; sse-starlette formats its own)."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def parse_sse(raw: str) -> list[tuple[str, dict]]:
    """Inverse of `sse()` for a whole stream body (used by the test harness)."""
    out = []
    for block in raw.replace("\r\n", "\n").split("\n\n"):
        ev, data = None, None
        for line in block.split("\n"):
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data = line[5:].strip()
        if ev and data is not None:
            out.append((ev, json.loads(data)))
    return out


def fallback_payload(reply: dict) -> dict:
    """`updates` of an fb_* / glossary node -> `fallback` event payload."""
    fb = reply.get("fallback") or {}
    return {"id": fb.get("id") or "glossary", "text": reply.get("text", ""),
            "component": reply.get("component"), "chips": reply.get("chips", [])}
