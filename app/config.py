"""App configuration."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
GEN_DIR = ROOT / "data" / "generated"
BKK = ZoneInfo("Asia/Bangkok")

POSTGRES_DSN = os.getenv("DATABASE_URL", "postgresql://idream:idream@localhost:5433/idream_chat")
MONGO_URI = os.getenv("MONGO_URI", "mongodb://idream:idreampassword@localhost:27018/?authSource=admin")
MONGO_DB = os.getenv("MONGO_DB", "idream_fleet")
MAX_LIMIT = 20                      # Governed API safety limit (hard cap on rows returned)
FALLBACK_DEFER_THRESHOLD = 2        # consecutive fallbacks before switching to "Defer"
EPISODE_GAP_SECONDS = 90            # consecutive per-minute windows <= this apart = same event
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "#dashboard")
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "mock")   # only "mock" implemented in this POC


def _flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


# ---- Governed API access (G-API) -----------------------------------------------------------------
GOVERNED_MODE = os.getenv("GOVERNED_MODE", "http").strip().lower()      # http | inprocess
GOVERNED_API_URL = os.getenv("GOVERNED_API_URL", "http://localhost:8081")
GOVERNED_TIMEOUT_S = float(os.getenv("GOVERNED_TIMEOUT_S", "5.0"))
GOVERNED_CONNECT_TIMEOUT_S = float(os.getenv("GOVERNED_CONNECT_TIMEOUT_S", "1.0"))
GOV_SERVICE_TOKEN = os.getenv("GOV_SERVICE_TOKEN", "dev-service-token")  # simulated service-to-service token

# ---- LLM budget / timeouts (G1, G2) -------------------------------------------------------------
LLM_CALL_BUDGET = int(os.getenv("LLM_CALL_BUDGET", "2"))                # max LLM calls per turn
LLM_CALL1_TIMEOUT_S = float(os.getenv("LLM_CALL1_TIMEOUT_S", "10"))     # whole call 1
LLM_CALL2_TIMEOUT_S = float(os.getenv("LLM_CALL2_TIMEOUT_S", "10"))     # per streamed chunk of call 2
GRAPH_RECURSION_LIMIT = int(os.getenv("GRAPH_RECURSION_LIMIT", "12"))   # loop guard only, NOT the LLM counter

# ---- MockLLM behaviour (simulated values: they prove the pipeline, not Qwen performance) ---------
MOCK_CALL1_MS = int(os.getenv("MOCK_CALL1_MS", "300"))
MOCK_TOKEN_MS = int(os.getenv("MOCK_TOKEN_MS", "30"))
MOCK_FAULT = os.getenv("MOCK_FAULT", "").strip() or None   # call1_bad_json|call1_timeout|call2_error|call2_timeout
POC_ENABLE_FAULTS = _flag("POC_ENABLE_FAULTS")             # allow X-Poc-Fault / X-Poc-Gov-Fault request headers

# ---- State backend (G4) --------------------------------------------------------------------------
ALLOW_MEMORY_FALLBACK = _flag("ALLOW_MEMORY_FALLBACK")     # dev/test only: explicit opt-in to MemorySaver
PG_POOL_MIN = int(os.getenv("PG_POOL_MIN", "2"))
PG_POOL_MAX = int(os.getenv("PG_POOL_MAX", "10"))
PG_CONNECT_TIMEOUT_S = float(os.getenv("PG_CONNECT_TIMEOUT_S", "5"))


def now() -> datetime:
    """'Current time' used by the bot. Override with POC_NOW=2026-10-12T21:00:00+07:00 for demos/tests."""
    fixed = os.getenv("POC_NOW")
    return datetime.fromisoformat(fixed).astimezone(BKK) if fixed else datetime.now(BKK)


def _risk_cfg() -> dict:
    f = GEN_DIR / "risk_config.json"
    if f.exists():
        return json.loads(f.read_text())
    return {"risk_scale_per_hour": 60000.0, "bands": [{"min": 65, "level": "HIGH"}, {"min": 40, "level": "MEDIUM"},
                                                      {"min": 0, "level": "LOW"}]}


RISK = _risk_cfg()
RISK_SCALE = float(RISK["risk_scale_per_hour"])


def risk_level(score: float) -> str:
    for b in sorted(RISK["bands"], key=lambda b: -b["min"]):
        if score >= b["min"]:
            return b["level"]
    return "LOW"


def risk_score(penalty: float, duration_s: float) -> float | None:
    """Identical to the generator: 100 * penalty_per_hour / RISK_SCALE, capped at 100."""
    if not duration_s:
        return None
    return round(min(100.0, 100.0 * float(penalty) / (float(duration_s) / 3600.0) / RISK_SCALE), 1)
