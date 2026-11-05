"""LLM black box.

`LLMClient` is the interface LangGraph depends on. `MockLLM` is a rule-based stand-in so the whole
flow runs without an API key. To plug in a real model later, implement the same 2 methods
(extract_intent -> JSON tool call, synthesize -> Thai text) and return it from `get_llm()`.
"""
from __future__ import annotations

import re
from typing import Protocol

from . import config
from .timeparse import find_time_phrase


class LLMClient(Protocol):
    name: str

    def extract_intent(self, text: str, context: dict) -> dict: ...
    def synthesize(self, tool: str, params: dict, period: dict | None, data: dict) -> str: ...


from .knowledge import FATIGUE_NOTE  # noqa: E402


# --------------------------------------------------------------------------- mock
DOMAIN_WORDS = ["คนขับ", "ทะเบียน", "รถ", "risk", "คะแนน", "เตือน", "ทริป", "เหตุการณ์", "อันดับ", "เสี่ยง",
                "ข้อมูล", "speed", "ง่วง", "เบรก"]
EVENT_KEYWORDS = [  # (regex, event_type)
    (r"เหนื่อยล้า|ขับนาน|ขับต่อเนื่อง|ง่วง|หลับใน|fatigue", "FATIGUE"), (r"ตามชิด|ระยะห่าง|headway", "HEADWAY"), (r"แซง", "OVERTAKING"),
    (r"เบรก", "HARSH_BRAKE"), (r"เร่งกระชาก|เร่งเครื่อง", "HARSH_ACCEL"), (r"โค้ง", "HARSH_CORNER"),
    (r"ขับเร็ว|ความเร็ว|เร็วเกิน|speeding", "SPEEDING"),
]
# ---- topics the i-DREAMS sample cannot answer (FB-06) --------------------------------------------
# kind "none": no such signal in the data. kind "closest": no direct signal, but Fatigue (driving time) is related.
NO_SUCH_TOPICS = [  # (regex, key, Thai name, kind)
    (r"โทรศัพท์|มือถือ|phone", "phone", "การใช้โทรศัพท์มือถือ", "none"),
    (r"บุหรี่|สูบ", "smoking", "การสูบบุหรี่", "none"),
    (r"ละสายตา|มองนอกถนน|eyes?\s*off", "eye_off_road", "การละสายตาจากถนน", "none"),
    (r"ชนด้านหน้า|ชนข้างหน้า|เตือนชน|fcw", "fcw", "การเตือนชนด้านหน้า", "none"),
    (r"หัวใจ|ibi|heart", "heart", "อัตราการเต้นของหัวใจ", "none"),
    (r"แซง", "overtaking", "การแซงผิดกฎ", "none"),
    (r"หาว|yawn", "yawn", "การหาว", "closest"),
    (r"หลับตา|กระพริบตา", "eye_close", "การหลับตา", "closest"),
]
# ---- glossary questions (answered from static text, no data access) -------------------------------
GLOSSARY_PATTERNS = [  # (regex, topic)
    (r"risk\s*score\s*(คือ|คืออะไร|คำนวณ|มาจาก|หมายถึง)|คะแนนความเสี่ยง.*(คืออะไร|คำนวณ|มาจาก)", "risk_score"),
    (r"(level|ระดับ).*(คืออะไร|หมายถึง)|เตือนระดับ.*หมายถึง", "level"),
    (r"(ข้อมูล|ชุดข้อมูล|i-?dreams?).*(คืออะไร|มาจากไหน|จริงไหม)|ข้อมูลนี้", "data"),
    (r"(ตอบ|ช่วย|รองรับ|ตรวจจับ).*(อะไรได้|เหตุการณ์อะไร|ได้บ้าง)", "supported"),
]
SQLISH = re.compile(r"[;'\"`]|--|\b(drop|delete|insert|update|alter|truncate|union|select)\b", re.I)
RE_PLATE = re.compile(r"\d{0,2}[ก-ฮ]{1,2}-\d{1,4}")
RE_PLATE_RAW = re.compile(r"ทะเบียน\s*(.+?)(?=\s+(?:ใน|เดือน|เมื่อ|วันนี้|วันที่|\d+\s*(?:วัน|เดือน|สัปดาห์))|$)")


class MockLLM:
    name = "mock-llm (rule-based)"

    # ---- Step 2 of the diagram: raw text -> intent + parameters (JSON) -----------------
    def extract_intent(self, text: str, context: dict) -> dict:
        t = text.strip()
        low = t.lower()
        params: dict = {}

        # entities
        m = RE_PLATE.search(t)
        if m and not SQLISH.search(t):
            params["license_plate"] = m.group(0)
        else:
            raw = RE_PLATE_RAW.search(t)
            if raw and (SQLISH.search(raw.group(1)) or re.search(r"\d", raw.group(1))):
                params["license_plate"] = raw.group(1).strip()     # passed through raw; Governed API will judge it
        # glossary / no-such-data are decided before tool selection (they never touch the Governed API)
        for rx, topic in GLOSSARY_PATTERNS:
            if re.search(rx, low) and not SQLISH.search(t):
                return {"tool_name": "glossary", "parameters": {"topic": topic}, "confidence": 0.9}
        for rx, key, name, kind in NO_SUCH_TOPICS:
            if re.search(rx, low) and not SQLISH.search(t):
                return {"tool_name": "no_such_data", "parameters": {"topic": key, "name": name, "kind": kind},
                        "confidence": 0.9}
        phrase = find_time_phrase(t)
        if phrase:
            params["relative_time"] = phrase
        etype = next((et for rx, et in EVENT_KEYWORDS if re.search(rx, low)), None)
        if etype:
            params["event_type"] = etype

        # follow-up: "อันดับ 1 ..."  (rank reference into the previous leaderboard)
        rank_ref = re.search(r"อันดับ\s*(?:ที่\s*)?(\d+)|อันดับหนึ่ง", t)
        if rank_ref:
            params["_rank_ref"] = int(rank_ref.group(1)) if rank_ref.group(1) else 1

        # tool selection
        top_n = re.search(r"(\d+)\s*อันดับ", t)
        if rank_ref and re.search(r"ปัญหา|เหตุการณ์|เตือน|พฤติกรรม", t):
            tool = "event_log"
        elif top_n or re.search(r"จัดอันดับ|เสี่ยงสูงสุด|leaderboard|top\s*\d", low):
            tool = "driver_ranking"
            if top_n:
                params["limit"] = int(top_n.group(1))
        elif "ทริป" in t:
            tool = "trip_timeline"
        elif re.search(r"risk\s*score|คะแนนความเสี่ยง|คะแนน", low):
            tool = "risk_score"
        elif re.search(r"ประวัติ(?:การ)?เตือน|แจ้งเตือน|warning", low):
            tool = "warning_history"
        elif etype or re.search(r"เหตุการณ์|กี่ครั้ง|ตรวจจับ|g7|log", low):
            tool = "event_log"
        elif any(w in low for w in DOMAIN_WORDS) and not re.search(r"อากาศ|กลอน|หุ้น|ข่าว", t):
            return {"tool_name": "ambiguous", "parameters": {k: v for k, v in params.items() if not k.startswith("_")},
                    "candidates": ["risk_score", "warning_history", "event_log"], "confidence": 0.4}
        else:
            return {"tool_name": None, "parameters": {}, "confidence": 0.0}

        return {"tool_name": tool, "parameters": params, "confidence": 0.9}

    # ---- Synthesis: tool result -> short Thai answer (details rendered by UI component) -
    def synthesize(self, tool: str, params: dict, period: dict | None, data: dict) -> str:
        who = params.get("license_plate") or params.get("driver_name") or ""
        lbl = period["label"] if period else ""
        if tool == "risk_score":
            trend = {"worse": "แนวโน้มแย่ลง", "better": "แนวโน้มดีขึ้น", "flat": "ทรงตัว", None: "ยังเทียบช่วงก่อนหน้าไม่ได้"}[data["trend"]]
            return (f"ทะเบียน {who} ช่วง {lbl} มี risk score {data['score']} ({data['level']}) จาก {data['trips']} ทริป "
                    f"— {trend} ดูรายละเอียดด้านล่างครับ")
        if tool == "warning_history":
            s = data["by_severity"]
            return (f"{who} ช่วง {lbl} มีการเตือนระดับอันตรายขึ้นไป {data['total']} ครั้ง "
                    f"(วิกฤต {s['HIGH']} / อันตราย {s['MEDIUM']}) แสดงล่าสุด {data['shown']} รายการครับ")
        if tool == "event_log":
            et = f" ประเภท {data['breakdown'][0]['name_th'].split(' (')[0]}" if data.get("event_type") and data["breakdown"] else ""
            top = data["breakdown"][0]["name_th"] if data["breakdown"] else "-"
            txt = f"{who} ช่วง {lbl} ตรวจพบเหตุการณ์{et} {data['total']} ครั้ง บ่อยที่สุดคือ {top}"
            if any(str(b.get("alert_code", "")).startswith("FATIGUE") for b in data["breakdown"]):
                txt += f" ({FATIGUE_NOTE})"
            return txt
        if tool == "driver_ranking":
            r = data["ranking"]
            return (f"{len(r)} อันดับความเสี่ยงสูงสุด ช่วง {lbl} ครับ — อันดับ 1 คือ {r[0]['driver_name']} "
                    f"({r[0]['license_plate']}) คะแนน {r[0]['score']}")
        if tool == "trip_timeline":
            n = len(data["trips"])
            return (f"สรุปทริปวันที่ {lbl} ของ {who} ครับ {n} ทริป พบเหตุการณ์ทั้งหมด {data['total_events']} ครั้ง "
                    f"(วิกฤต {data['by_severity']['HIGH']})")
        return "เรียบร้อยครับ"


def get_llm() -> LLMClient:
    if config.LLM_PROVIDER != "mock":
        raise NotImplementedError("Only the mock LLM is implemented in this POC. Implement LLMClient and wire it here.")
    return MockLLM()
