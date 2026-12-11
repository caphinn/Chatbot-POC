"""Fault injection (dev only): header `X-Fault`, honoured only when GOV_ENABLE_FAULTS=1.

  latency:800   sleep 800 ms before answering
  error500      return 500 UPSTREAM_ERROR
  timeout       sleep far longer than the client timeout
  empty         answer normally but mark the result empty (drives FB-04 / S5)
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

ENABLED = os.getenv("GOV_ENABLE_FAULTS", "0").strip().lower() in ("1", "true", "yes", "on")
TIMEOUT_SLEEP_S = float(os.getenv("GOV_FAULT_TIMEOUT_SLEEP_S", "30"))


@dataclass
class Fault:
    kind: str | None = None
    arg: float = 0.0


def parse(header: str | None) -> Fault:
    if not ENABLED or not header:
        return Fault()
    kind, _, arg = header.partition(":")
    kind = kind.strip().lower()
    if kind not in ("latency", "error500", "timeout", "empty"):
        return Fault()
    try:
        return Fault(kind, float(arg) if arg else 0.0)
    except ValueError:
        return Fault(kind)


async def before(f: Fault) -> None:
    """Apply the delay-type faults."""
    if f.kind == "latency":
        await asyncio.sleep(f.arg / 1000)
    elif f.kind == "timeout":
        await asyncio.sleep(TIMEOUT_SLEEP_S)
