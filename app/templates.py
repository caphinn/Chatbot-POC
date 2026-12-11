"""Deterministic Thai answer templates (NOT an LLM).

Moved out of `MockLLM.synthesize` so that it is also the fallback text when call 2 fails (G2): the card
already holds the correct data, so a failed call 2 degrades to this text instead of an error.
"""
from __future__ import annotations

from typing import Iterator

from .knowledge import FATIGUE_NOTE


def template_text(tool: str, params: dict, period: dict | None, data: dict) -> str:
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


def chunk_text(text: str, size: int = 4) -> Iterator[str]:
    """Split Thai text (no spaces between words) into ~`size`-character pieces for fake streaming."""
    for i in range(0, len(text), size):
        yield text[i:i + size]
