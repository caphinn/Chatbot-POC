"""Smoke test: run every demo scenario through the LangGraph flow (needs Postgres + MongoDB running and seeded: docker compose up -d; python scripts/seed_mongo.py).

  python tests/smoke_test.py
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

# The generated data ends at the anchor date in risk_config.json. "ล่าสุด / 3 วันที่ผ่านมา" is relative to now(), so pin
# "now" to the data's anchor (unless POC_NOW is already set) -- otherwise the test fails a few days after data generation.
import json  # noqa: E402
import os  # noqa: E402
_cfg = Path(__file__).resolve().parents[1] / "data" / "generated" / "risk_config.json"
if "POC_NOW" not in os.environ and _cfg.exists():
    os.environ["POC_NOW"] = json.loads(_cfg.read_text(encoding="utf-8"))["anchor_date"] + "T21:00:00+07:00"

from app import graph  # noqa: E402
from app.scenarios import scenarios  # noqa: E402

flat = {i["id"]: i for g in scenarios() for i in g["items"]}
fails = 0


def run(tid, sid, expect_fb=None, expect_comp=None, role=None):
    global fails
    it = flat[sid]
    r = graph.chat(tid, it["text"], role or it.get("role", "manager"))
    fb = (r["fallback"] or {}).get("id")
    comp = (r["component"] or {}).get("type")
    ok = fb == expect_fb and (expect_comp is None or comp == expect_comp)
    fails += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {sid:7s} fb={fb} comp={comp}\n        Q: {it['text']}\n        A: {r['text']}")
    return r


T = lambda: uuid.uuid4().hex  # noqa: E731
run(T(), "UC-01", None, "stat_tile")
run(T(), "UC-02", None, "alert_list")
run(T(), "UC-03", None, "event_log")
t = T()
run(t, "UC-04", None, "ranking")
run(t, "UC-04b", None, "event_log")
run(T(), "UC-04b", "FB-03")            # follow-up without memory
run(T(), "UC-05", None, "timeline")
run(T(), "FB-01", "FB-01")
run(T(), "FB-02", "FB-02")
run(T(), "FB-03", "FB-03")
run(T(), "FB-04a", "FB-04")
run(T(), "FB-04b", "FB-04")
run(T(), "GR-01", "GR-01")
run(T(), "GR-01b", "GR-01")
run(T(), "GR-02", "GR-02", role="viewer")
t = T()
run(t, "FB-01", "FB-01")
run(t, "FB-01", "FB-05")               # 2nd consecutive fallback -> defer
run(t, "FB-01", "FB-01")               # counter reset
# ---- WP2-WP4: FB-06, glossary, Fatigue wording ----
run(T(), "FB-06a", "FB-06")            # phone: no such data
run(T(), "FB-06b", "FB-06")            # yawn: closest answer (Fatigue)
run(T(), "GL-01", None, "info_card")   # glossary: risk score
run(T(), "GL-02", None, "info_card")
run(T(), "GL-03", None, "info_card")
run(T(), "GL-04", None, "info_card")
t = T()
run(t, "FB-01", "FB-01")
run(t, "FB-06a", "FB-06")              # FB-06 must NOT count towards FB-05
run(t, "FB-01", "FB-05")               # 2nd real fallback -> defer
print("\nFAILED:", fails)
sys.exit(1 if fails else 0)
