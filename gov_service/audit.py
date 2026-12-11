"""Audit log (JSONL) -- simulates the real service's audit log.

One line per request: {ts, request_id, user_id, role, tool, params_hash, status, duration_ms}.
Raw parameter values are NOT stored, only a hash (open question: confirm with P5 / PDPA whether raw is allowed).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

AUDIT_PATH = Path(os.getenv("GOV_AUDIT_PATH", "logs/gov_audit.jsonl"))
_lock = threading.Lock()


def params_hash(params: dict) -> str:
    canon = json.dumps(params, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def write(*, request_id: str | None, user_id: str | None, role: str | None, tool: str, params: dict,
          status: int, duration_ms: float) -> None:
    rec = {"ts": datetime.now(timezone.utc).isoformat(), "request_id": request_id, "user_id": user_id, "role": role,
           "tool": tool, "params_hash": params_hash(params), "status": status, "duration_ms": round(duration_ms, 1)}
    with _lock:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
