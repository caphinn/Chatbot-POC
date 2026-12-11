"""G-API tests: gov_service over HTTP == in-process `execute()`.

Needs MongoDB (seeded) and gov_service running with faults enabled:
  GOV_ENABLE_FAULTS=1 python -m uvicorn gov_service.main:app --port 8081
  python tests/test_gov_http.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

_cfg = Path(__file__).resolve().parents[1] / "data" / "generated" / "risk_config.json"
if "POC_NOW" not in os.environ and _cfg.exists():       # NOTE: gov_service must be started with the same POC_NOW
    os.environ["POC_NOW"] = json.loads(_cfg.read_text(encoding="utf-8"))["anchor_date"] + "T21:00:00+07:00"
os.environ["GOVERNED_MODE"] = "http"
os.environ["POC_ENABLE_FAULTS"] = "1"

from app import config, governed_api, governed_client  # noqa: E402
from app.governed_api import Forbidden, InvalidParam, MissingParams  # noqa: E402
from app.scenarios import sample_context  # noqa: E402

fails = 0
PL = sample_context()["plate"]
DATE = sample_context()["date_th"]


def check(name, cond):
    global fails
    fails += not cond
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def call(tool, params, role="manager", fault=None):
    return await governed_client.call_tool(tool, params, role=role, user_id="test-user", request_id=uuid.uuid4().hex,
                                           thread_id="t", fault=fault)


async def raised(exc, coro):
    try:
        await coro
    except exc as e:
        return e
    except Exception as e:  # noqa: BLE001
        print("   unexpected:", repr(e))
    return None


CASES = {
    "risk_score": {"license_plate": PL, "relative_time": "52 วันล่าสุด"},
    "warning_history": {"license_plate": PL, "relative_time": "52 วันล่าสุด"},
    "event_log": {"license_plate": PL, "relative_time": "52 วันล่าสุด"},
    "driver_ranking": {"relative_time": "52 วันล่าสุด", "limit": 5},
    "trip_timeline": {"license_plate": PL, "relative_time": DATE},
}


async def main():
    await governed_client.open_client()
    try:
        for tool, params in CASES.items():
            via_http = await call(tool, params)
            direct = asdict(governed_api.execute(tool, params, role="manager"))
            for d in (via_http, direct):
                d.pop("pipeline", None)
            check(f"HTTP == in-process: {tool}", json.dumps(via_http, sort_keys=True, default=str) ==
                  json.dumps(direct, sort_keys=True, default=str))

        e = await raised(Forbidden, call("driver_ranking", CASES["driver_ranking"], role="viewer"))
        check("viewer + driver_ranking -> 403 -> Forbidden", e is not None)

        e = await raised(MissingParams, call("risk_score", {}))
        check("no plate/time -> 422 -> MissingParams with both fields", e is not None and set(e.fields) == {"identity", "relative_time"})

        e = await raised(InvalidParam, call("risk_score", {"license_plate": f"{PL}'; DROP TABLE x; --", "relative_time": "7 วัน"}))
        check("injection -> 400 INJECTION -> InvalidParam", e is not None and e.code == "INJECTION")

        e = await raised(InvalidParam, call("nope", {}))
        check("unknown tool -> 400 UNKNOWN_TOOL", e is not None and e.code == "UNKNOWN_TOOL")

        e = await raised(governed_client.GovernedUnavailable, call("risk_score", CASES["risk_score"], fault="error500"))
        check("X-Fault: error500 -> GovernedUnavailable", e is not None)

        t0 = time.perf_counter()
        e = await raised(governed_client.GovernedUnavailable, call("risk_score", CASES["risk_score"], fault="timeout"))
        dt = time.perf_counter() - t0
        check(f"X-Fault: timeout -> client gives up at ~{config.GOVERNED_TIMEOUT_S}s (took {dt:.1f}s)",
              e is not None and dt < config.GOVERNED_TIMEOUT_S + 2)

        r = await call("risk_score", CASES["risk_score"], fault="empty")
        check("X-Fault: empty -> empty=True", r["empty"] is True)

        audit = Path(os.getenv("GOV_AUDIT_PATH", "logs/gov_audit.jsonl"))
        check("audit log exists (run from the same folder as gov_service)", audit.exists() and audit.stat().st_size > 0)
    finally:
        await governed_client.close_client()


asyncio.run(main())
print("\nFAILED:", fails)
sys.exit(1 if fails else 0)
