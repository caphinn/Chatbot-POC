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
