"""Offline test (no database, no LangGraph): intent extraction (rule logic = MockLLM.classify), FB-06 / glossary routing and wording.

  python tests/offline_test.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app import knowledge  # noqa: E402
from app.llm import MockLLM, validate_call1, LLMBadOutput  # noqa: E402
from app.templates import template_text  # noqa: E402

PL = "1กก-9999"
m = MockLLM()
fails = 0


def check(name, cond):
    global fails
    fails += not cond
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


def tool(text):
    return m.classify(text, {})["tool_name"]


# existing behaviour must not change
check("UC-01 risk score", tool(f"รายงาน risk score ของทะเบียน {PL} ใน 52 วันล่าสุด") == "risk_score")
check("UC-02 warning history", tool(f"หาประวัติการเตือนของทะเบียน {PL} ใน 3 วันที่ผ่านมา") == "warning_history")
check("UC-03 speeding count", tool(f"ทะเบียน {PL} ขับเร็วเกินกำหนดกี่ครั้งใน 7 วันที่ผ่านมา") == "event_log")
check("UC-03 event count", tool(f"ทะเบียน {PL} มีเหตุการณ์ที่ตรวจจับได้กี่ครั้งใน 52 วันล่าสุด") == "event_log")
check("UC-04 ranking", tool("คนขับ 5 อันดับที่มีความเสี่ยงสูงสุดใน 52 วันล่าสุด คือใครบ้าง") == "driver_ranking")
check("UC-04b follow-up", tool("อันดับ 1 มีปัญหาอะไรบ้าง") == "event_log")
check("UC-05 timeline", tool(f"ขอดูรายละเอียดทั้งหมดของทริปวันที่ 12 ต.ค. ของทะเบียน {PL} เรียงตามเวลา") == "trip_timeline")
check("FB-01 out of domain", tool("วันนี้อากาศเป็นไงบ้าง") is None)
check("FB-02 ambiguous", tool(f"ดูข้อมูลคนขับทะเบียน {PL} หน่อย") == "ambiguous")
check("FB-03 missing param (still risk_score)", tool("รายงาน risk score ให้หน่อย") == "risk_score")
check("GR-01 injection keeps tool", tool(f"รายงาน risk score ของทะเบียน {PL}'; DROP TABLE driver_events; -- ใน 52 วันล่าสุด") == "risk_score")

# WP2: Fatigue wording
for w in ["ความเหนื่อยล้า", "ขับนาน", "ขับต่อเนื่อง", "ง่วง", "fatigue"]:
    r = m.classify(f"ทะเบียน {PL} {w}กี่ครั้งใน 7 วัน", {})
    check(f"fatigue keyword '{w}' -> FATIGUE event_log",
          r["tool_name"] == "event_log" and r["parameters"].get("event_type") == "FATIGUE")

# WP3: FB-06
for w, key, kind in [("ใช้โทรศัพท์มือถือ", "phone", "none"), ("สูบบุหรี่", "smoking", "none"),
                     ("ละสายตาจากถนน", "eye_off_road", "none"), ("เตือนชนด้านหน้า", "fcw", "none"),
                     ("หัวใจเต้น", "heart", "none"), ("แซง", "overtaking", "none"),
                     ("หาว", "yawn", "closest"), ("หลับตา", "eye_close", "closest")]:
    r = m.classify(f"ทะเบียน {PL} {w}กี่ครั้งใน 7 วัน", {})
    p = r["parameters"]
    check(f"FB-06 '{w}'", r["tool_name"] == "no_such_data" and p["topic"] == key and p["kind"] == kind)
    txt = knowledge.no_such_data_text(p["topic"], p["name"], p["kind"])
    check(f"FB-06 text for '{w}' is honest",
          ("ไม่มี" in txt) and (kind != "closest" or "ความเหนื่อยล้า" in txt) and "ตรวจพบ" not in txt)

# WP4: glossary
for text, topic in [("risk score คืออะไร คำนวณยังไง", "risk_score"), ("ข้อมูลนี้คืออะไร มาจากไหน", "data"),
                    ("ระดับเตือน level หมายถึงอะไร", "level"), ("ตอบเรื่องอะไรได้บ้าง", "supported")]:
    r = m.classify(text, {})
    check(f"glossary '{text}'", r["tool_name"] == "glossary" and r["parameters"]["topic"] == topic)
for topic, k in knowledge.GLOSSARY.items():
    check(f"glossary '{topic}' has text+body", bool(k["title"] and k["text"] and k["body"]))
check("glossary risk_score mentions temporary + level 1 rule",
      "ชั่วคราว" in knowledge.GLOSSARY["risk_score"]["body"] and "ระดับ 1" in knowledge.GLOSSARY["risk_score"]["body"])
check("glossary data says plates/names are synthetic", "สังเคราะห์" in knowledge.GLOSSARY["data"]["body"])
check("no claim of detecting symptoms anywhere",
      all("ตรวจพบการหาว" not in v["body"] + v["text"] for v in knowledge.GLOSSARY.values()))

# Fatigue disclosure in synthesized answers
data = {"total": 3, "event_type": "FATIGUE", "breakdown": [{"alert_code": "FATIGUE_L2", "name_th": "ความเหนื่อยล้า (อันตราย)"}]}
txt = template_text("event_log", {"license_plate": PL}, {"label": "7 วันที่ผ่านมา"}, data)
check("fatigue answer discloses driving-time basis", "ระยะเวลาขับ" in txt)
data2 = {"total": 3, "event_type": "SPEEDING", "breakdown": [{"alert_code": "SPEEDING_L2", "name_th": "ขับเร็วเกินกำหนด (อันตราย)"}]}
check("non-fatigue answer has no fatigue note", "ระยะเวลาขับ" not in template_text("event_log", {"license_plate": PL}, {"label": "x"}, data2))

print("\nFAILED:", fails)
sys.exit(1 if fails else 0)
