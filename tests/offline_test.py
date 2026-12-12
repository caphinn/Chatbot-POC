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

# ---- memory across turns: detector, rules (R2/R3/R5), reducer (no database) ----------------------------------
from app import config, followup, memory  # noqa: E402

for text, flag, expected in [
        ("ประวัติเตือนของคันเดิม", "entity_ref", True), ("คนนั้นมีปัญหาอะไร", "entity_ref", True),
        ("รายงาน risk score ของทะเบียน 1กก-9999", "entity_ref", False),
        ("แล้วเมื่อวานล่ะ", "topic_omitted", True), ("แล้ว 30 วันล่ะ", "topic_omitted", True),
        ("ขอย้อนหลัง 30 วันครับ", "topic_omitted", True), ("แล้วคันเดิมล่ะ", "topic_omitted", True),
        ("แล้ว 2กข-5678 ล่ะ", "topic_omitted", True), ("แล้วอากาศล่ะ", "topic_omitted", False),
        ("เมื่อวาน", "topic_omitted", False), ("ไม่ใช่ ทะเบียน 2กข-5678", "correction", True),
        ("หมายถึง 2กข-5678", "correction", True), ("ประวัติเตือนของคันเดิม", "correction", False)]:
    check(f"detect('{text}').{flag} == {expected}", followup.detect(text)[flag] is expected)
check("bare duration becomes a rolling phrase", followup.find_time("แล้ว 30 วันล่ะ") == "30 วันล่าสุด")
check("full time phrases are unchanged", followup.find_time("ใน 7 วันที่ผ่านมา") == "7 วันที่ผ่านมา"
      and followup.find_time("ทริปวันที่ 12 ต.ค.") == "วันที่ 12 ต.ค.")

check("a plate that looks like a date is not a time (1กค = 1 ก.ค.)", followup.find_time("1กค-4582") is None
      and m.classify("ประวัติเตือนของทะเบียน 1กค-4582", {})["parameters"] == {"license_plate": "1กค-4582"})
check("...while a real date next to a plate is still found",
      followup.find_time("ทะเบียน 1กค-4582 วันที่ 1 ก.ค.") == "วันที่ 1 ก.ค.")
r = m.classify("1กข-1234", {})
check("call 1 returns entities even with no tool", r["tool_name"] is None and r["parameters"] == {"license_plate": "1กข-1234"})
check("...and validate_call1 accepts it", validate_call1(r)["parameters"] == {"license_plate": "1กข-1234"})

SLOTS = {"last_tool": "event_log", "last_plate": PL, "last_time": "7 วันที่ผ่านมา", "last_event_type": "SPEEDING"}


def route(text, state):
    c = m.classify(text, {})
    return followup.route_followup(text, c["tool_name"], c["parameters"], state)


r = route("แล้ว 30 วันล่ะ", SLOTS)
check("R2: same tool/plate/event_type, new time", r["rule"] == "R2" and r["tool"] == "event_log" and r["params"] == {
    "license_plate": PL, "relative_time": "30 วันล่าสุด", "event_type": "SPEEDING"})
r = route("ไม่ใช่ ทะเบียน 2กข-5678", SLOTS)
check("R3: entity replaced, tool and time kept", r["rule"] == "R3" and r["tool"] == "event_log"
      and r["params"]["license_plate"] == "2กข-5678" and r["params"]["relative_time"] == "7 วันที่ผ่านมา")
check("R3: two plates in one correction -> no guessing", route("ไม่ใช่ 1กก-1111 หมายถึง 2กข-2222", SLOTS)["rule"] is None)
check("no marker -> nothing inherited", route("1กข-1234", SLOTS)["rule"] is None)
check("'แล้วอากาศล่ะ' is not a follow-up", route("แล้วอากาศล่ะ", SLOTS)["rule"] is None)
check("no last_tool -> nothing inherited", route("แล้วเมื่อวานล่ะ", {})["rule"] is None)

PENDING = {"pending_tool": {"tool": "risk_score", "params": {"relative_time": "7 วันล่าสุด"}, "missing": ["identity"]}}
r = route("1กข-1234", PENDING)
check("R5: a bare plate completes the pending tool", r["rule"] == "R5" and r["tool"] == "risk_score"
      and r["params"] == {"relative_time": "7 วันล่าสุด", "license_plate": "1กข-1234"})
r = route("ทะเบียน 1กข-1234 ครับ", PENDING)
check("R5: ...also inside a short answer", r["rule"] == "R5" and r["params"]["license_plate"] == "1กข-1234")
r = route("วันนี้อากาศเป็นไงบ้าง", PENDING)
check("R5: unrelated message drops pending_tool", r["rule"] is None and r["pending"] is None and r["tool"] is None)
T_PENDING = {"pending_tool": {"tool": "risk_score", "params": {"license_plate": PL}, "missing": ["relative_time"]}}
check("R5: bare duration answers a missing time", route("30 วัน", T_PENDING)["params"].get("relative_time") == "30 วันล่าสุด")
check("R5: OOD text that contains a time does not fill it", route("วันนี้อากาศเป็นไงบ้าง", T_PENDING)["rule"] is None)
check("R5: another tool wins over pending", route("หาประวัติการเตือนของทะเบียน 1กข-1234", PENDING)["rule"] is None)

p, inh, conf = followup.inherit_entity({"license_plate": "9ฮฮ-1"}, SLOTS, "ประวัติเตือนของคันเดิม")
check("slot beats an entity the user did not type (DEC-20)", p["license_plate"] == PL and conf == [
    {"param": "license_plate", "llm": "9ฮฮ-1", "used": PL}])
p, inh, conf = followup.inherit_entity({"license_plate": "9ฮฮ-1"}, {}, "ประวัติเตือนของคันเดิม")
check("...and with an empty slot the guess is dropped", "license_plate" not in p and bool(conf))

pair = lambda i: [{"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": f"a{i}"}]  # noqa: E731
msgs = []
for i in range(5):
    msgs = memory.append_capped(msgs, pair(i))
cap = 2 * config.MEMORY_MAX_TURNS
check("append_capped keeps at most 2 x MEMORY_MAX_TURNS, whole pairs", len(msgs) == cap and msgs[0]["role"] == "user"
      and msgs[-1]["content"] == "a4")
odd = memory.append_capped([{"role": "assistant", "content": "lonely"}], pair(9))
check("append_capped never starts with an assistant message", odd[0]["role"] == "user")
check("clip_text cuts and marks", memory.clip_text("ก" * 20, 10) == "ก" * 9 + "…" and memory.clip_text("สั้น", 10) == "สั้น")
pair_ = memory.turn_messages("'; DROP TABLE x; --", {"text": "ok", "fallback": {"id": "FB-01"}}, "ood")
check("injection text is stored as a placeholder", pair_[0]["content"] == memory.REJECTED_PLACEHOLDER
      and pair_[1]["kind"] == "FB-01")

print("\nFAILED:", fails)
sys.exit(1 if fails else 0)
