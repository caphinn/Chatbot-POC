"""Demo scenarios (click-to-ask buttons) built from the real data in Postgres, so plates/dates always exist."""
from __future__ import annotations

from functools import lru_cache

from datetime import datetime, timedelta, timezone

from . import config
from .governed_api import get_mongo_db
from .timeparse import TH_MONTH_SHORT


# Reindexed use-case / fallback ids  ->  where they came from in "ChatBot use-case.md"
USE_CASES = {
    "UC-01": dict(name="Driver Risk Score", old="REQ-02", tier="Tier 1", tool="risk_score", ui="Stat tile + daily bars"),
    "UC-02": dict(name="Warning History", old="REQ-03", tier="Tier 1", tool="warning_history", ui="Alert cards (severity colour)"),
    "UC-03": dict(name="AI Event Log (G7-style)", old="REQ-04", tier="Tier 1", tool="event_log", ui="Stat + breakdown + timeline"),
    "UC-04": dict(name="Driver Ranking / Leaderboard", old="REQ-09", tier="Tier 1", tool="driver_ranking", ui="Ranking table + horizontal bars"),
    "UC-05": dict(name="Trip Timeline Reconstruction", old="REQ-07", tier="Tier 2", tool="trip_timeline", ui="Timeline card"),
}
FALLBACKS = {
    "FB-01": dict(name="Out-of-domain", old="Case A", strategy="Options"),
    "FB-02": dict(name="Ambiguous multi-match", old="Case B", strategy="Options"),
    "FB-03": dict(name="Missing required parameter", old="Case C", strategy="Keyword confirmation + out-of-vocabulary explanation"),
    "FB-04": dict(name="No data found", old="Case D", strategy="Actionable resource"),
    "FB-05": dict(name="Repeated failure -> Defer", old="Case F", strategy="Defer"),
    "FB-06": dict(name="No such data in this dataset", old="(new - D-15)", strategy="Say what is missing + closest answer (not counted in FB-05)"),
    "FB-07": dict(name="System unavailable (Governed API down/timeout)", old="(new - plan Q1)", strategy="Say the system is down + retry (not counted in FB-05)"),
}
GUARDS = {
    "GR-01": dict(name="Input guard / validation reject", old="(new - from architecture diagram)"),
    "GR-02": dict(name="RBAC reject", old="(new - from architecture diagram)"),
}


@lru_cache(maxsize=1)
def sample_context() -> dict:
    """Pick a plate/date that really has data (computed once)."""
    db = get_mongo_db()
    now = config.now()
    cutoff = (now - timedelta(days=3)).astimezone(timezone.utc).replace(tzinfo=None)

    pipeline = [
        {"$match": {"occurred_at": {"$gt": cutoff}}},
        {"$group": {"_id": "$license_plate", "cnt": {"$sum": 1}}},
        {"$sort": {"cnt": -1}},
        {"$limit": 1},
    ]
    res = list(db.driver_events.aggregate(pipeline))
    if not res:
        res = list(
            db.driver_trip_histories.aggregate([
                {"$group": {"_id": "$license_plate", "cnt": {"$sum": 1}}},
                {"$sort": {"cnt": -1}},
                {"$limit": 1},
            ])
        )
    plate = res[0]["_id"]

    d_pipeline = [
        {"$match": {"license_plate": plate}},
        {
            "$project": {
                "d": {
                    "$dateToString": {
                        "format": "%Y-%m-%d",
                        "date": "$trip_start",
                        "timezone": "+07:00",
                    }
                }
            }
        },
        {"$group": {"_id": "$d", "cnt": {"$sum": 1}}},
        {"$sort": {"cnt": -1, "_id": -1}},
        {"$limit": 1},
    ]
    d_res = list(db.driver_trip_histories.aggregate(d_pipeline))
    date_str = d_res[0]["_id"]  # "2026-10-12"
    d_obj = datetime.strptime(date_str, "%Y-%m-%d")
    return {"plate": plate, "date_th": f"{d_obj.day} {TH_MONTH_SHORT[d_obj.month]}", "date": date_str}


def examples(plate: str | None = None, time: str = "52 วันล่าสุด") -> dict[str, str]:
    c = sample_context()
    pl = plate or c["plate"]
    return {
        "risk_score": f"รายงาน risk score ของทะเบียน {pl} ใน {time}",
        "warning_history": f"หาประวัติการเตือนของทะเบียน {pl} ใน {time}",
        "event_log": f"ทะเบียน {pl} มีเหตุการณ์ที่ตรวจจับได้กี่ครั้งใน {time}",
        "driver_ranking": f"คนขับ 5 อันดับที่มีความเสี่ยงสูงสุดใน {time} คือใครบ้าง",
        "trip_timeline": f"ขอดูรายละเอียดทั้งหมดของทริปวันที่ {c['date_th']} ของทะเบียน {pl} เรียงตามเวลา",
    }


def scenarios() -> list[dict]:
    c = sample_context()
    pl = c["plate"]
    ex = examples()
    S = lambda gid, label, text, **kw: dict(id=gid, label=label, text=text, **kw)  # noqa: E731
    return [
        dict(group="✅ Happy path (ถามแล้วตอบได้)", items=[
            S("UC-01", "Risk score ของทะเบียนหนึ่ง", ex["risk_score"], hint="เดิม REQ-02 · Tier 1"),
            S("UC-02", "ประวัติการเตือน 3 วันล่าสุด", f"หาประวัติการเตือนของทะเบียน {pl} ใน 3 วันที่ผ่านมา", hint="เดิม REQ-03 · Tier 1"),
            S("UC-03", "นับเหตุการณ์ 'ขับเร็ว' 7 วัน", f"ทะเบียน {pl} ขับเร็วเกินกำหนดกี่ครั้งใน 7 วันที่ผ่านมา", hint="เดิม REQ-04 · Tier 1"),
            S("UC-04", "5 อันดับคนขับเสี่ยงสูงสุด", ex["driver_ranking"], hint="เดิม REQ-09 · Tier 1"),
            S("UC-04b", "↳ ถามต่อ: อันดับ 1 มีปัญหาอะไร", "อันดับ 1 มีปัญหาอะไรบ้าง", hint="conversation memory (กด UC-04 ก่อน)"),
            S("UC-05", "ไทม์ไลน์ทริปรายวัน", ex["trip_timeline"], hint="เดิม REQ-07 · Tier 2"),
        ]),
        dict(group="🚫 Fallback (ถามแล้วโดน reject / ขอข้อมูลเพิ่ม)", items=[
            S("FB-01", "ถามนอกเรื่อง: อากาศ", "วันนี้อากาศเป็นไงบ้าง", hint="เดิม Case A · กด 2 ครั้งติด → FB-05"),
            S("FB-02", "ถามกำกวม: ดูข้อมูลคนขับ", f"ดูข้อมูลคนขับทะเบียน {pl} หน่อย", hint="เดิม Case B"),
            S("FB-03", "ขาด parameter", "รายงาน risk score ให้หน่อย", hint="เดิม Case C"),
            S("FB-04a", "ไม่พบข้อมูล: ทะเบียนไม่มีในระบบ", "รายงาน risk score ของทะเบียน 9ขข-0000 ใน 52 วันล่าสุด", hint="เดิม Case D"),
            S("FB-04b", "ไม่พบข้อมูล: วันที่ไม่มีทริป (1 ม.ค.)", f"หาประวัติการเตือนของทะเบียน {pl} วันที่ 1 ม.ค.", hint="เดิม Case D"),
        ]),
        dict(group="ℹ️ ข้อมูลนี้คืออะไร / ไม่มีข้อมูล (ไม่เข้า Governed API)", items=[
            S("GL-01", "risk score คืออะไร", "risk score คืออะไร คำนวณยังไง", hint="glossary · D-16"),
            S("GL-02", "ข้อมูลนี้คืออะไร", "ข้อมูลนี้คืออะไร มาจากไหน", hint="glossary · D-13"),
            S("GL-03", "ระดับเตือน (level) หมายถึงอะไร", "ระดับเตือน level หมายถึงอะไร", hint="glossary"),
            S("GL-04", "ตอบเรื่องอะไรได้บ้าง", "ตอบเรื่องอะไรได้บ้าง", hint="glossary"),
            S("FB-06a", "ถามมือถือ (ไม่มีข้อมูล)", f"ทะเบียน {pl} ใช้โทรศัพท์มือถือกี่ครั้งใน 7 วันที่ผ่านมา", hint="FB-06 · ไม่นับใน FB-05"),
            S("FB-06b", "ถามหาว (ใกล้เคียง = ความเหนื่อยล้า)", f"ทะเบียน {pl} หาวกี่ครั้งใน 7 วันที่ผ่านมา", hint="FB-06 · closest answer"),
            S("UC-03b", "นับเหตุการณ์ความเหนื่อยล้า", f"ทะเบียน {pl} ความเหนื่อยล้ากี่ครั้งใน 52 วันล่าสุด", hint="Fatigue = เวลาขับ · D-01"),
        ]),
        dict(group="🛡️ Guardrails (Governed API)", items=[
            S("GR-01", "SQL injection ในทะเบียน", f"รายงาน risk score ของทะเบียน {pl}'; DROP TABLE driver_events; -- ใน 52 วันล่าสุด", hint="Input guard"),
            S("GR-01b", "รูปแบบทะเบียนผิด", "รายงาน risk score ของทะเบียน 12345 ใน 52 วันล่าสุด", hint="Pydantic validation"),
            S("GR-02", "Viewer ขอ leaderboard (ไม่มีสิทธิ์)", ex["driver_ranking"], hint="RBAC · เปลี่ยน role เป็น viewer", role="viewer"),
        ]),
    ]
