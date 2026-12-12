"""Temporal Normalizer + time-phrase finder (Thai).

normalize("ช่วงบ่ายเมื่อวาน", now) -> TimeRange(start, end, label)   (Asia/Bangkok, end exclusive)
find_time_phrase(text)             -> the phrase inside a free-text question (used by the mock LLM)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import BKK

MONTHS = {  # dots stripped
    "มค": 1, "มกราคม": 1, "กพ": 2, "กุมภาพันธ์": 2, "มีค": 3, "มีนาคม": 3, "เมย": 4, "เมษายน": 4,
    "พค": 5, "พฤษภาคม": 5, "มิย": 6, "มิถุนายน": 6, "กค": 7, "กรกฎาคม": 7, "สค": 8, "สิงหาคม": 8,
    "กย": 9, "กันยายน": 9, "ตค": 10, "ตุลาคม": 10, "พย": 11, "พฤศจิกายน": 11, "ธค": 12, "ธันวาคม": 12,
}
TH_MONTH_SHORT = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
_MONTH_ALT = "|".join(sorted(
    [re.escape(k) if len(k) > 4 else k for k in
     ["มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม",
      "พฤศจิกายน", "ธันวาคม"]], key=len, reverse=True) +
    [r"ม\.?ค\.?", r"ก\.?พ\.?", r"มี\.?ค\.?", r"เม\.?ย\.?", r"พ\.?ค\.?", r"มิ\.?ย\.?", r"ก\.?ค\.?", r"ส\.?ค\.?",
     r"ก\.?ย\.?", r"ต\.?ค\.?", r"พ\.?ย\.?", r"ธ\.?ค\.?"])

RE_DATE_TH = re.compile(rf"(?:วันที่\s*)?(\d{{1,2}})\s*({_MONTH_ALT})")
RE_DATE_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
RE_ROLLING = re.compile(r"(\d+)\s*(วัน|สัปดาห์|อาทิตย์|เดือน|ชั่วโมง|ชม\.)\s*(?:ที่ผ่านมา|ล่าสุด|ที่แล้ว|ย้อนหลัง)")
RE_CAL = re.compile(r"(สัปดาห์|อาทิตย์|เดือน)(นี้|ที่แล้ว|ที่ผ่านมา)")
RE_DAY = re.compile(r"เมื่อวานซืน|เมื่อวาน(?:นี้)?|วันนี้")
RE_DAYPART = re.compile(r"(?:ช่วง)?(เช้า|บ่าย|เย็น|ค่ำ|ดึก|กลางคืน)")
RE_PLATE_TOKEN = re.compile(r"\d{0,2}[ก-ฮ]{1,2}-\d{1,4}")   # "1กค-4582" must not be read as "1 ก.ค."
DAYPARTS = {"เช้า": (6, 12), "บ่าย": (12, 18), "เย็น": (16, 20), "ค่ำ": (18, 22), "กลางคืน": (18, 24), "ดึก": (22, 30)}


@dataclass
class TimeRange:
    start: datetime
    end: datetime
    label: str

    def as_dict(self) -> dict:
        return {"start_time": self.start.isoformat(), "end_time": self.end.isoformat(), "label": self.label}


class TimeParseError(ValueError):
    pass


def _month_no(token: str) -> int:
    return MONTHS[token.replace(".", "")]


def _day0(d: datetime) -> datetime:
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


def fmt_date_th(d: datetime) -> str:
    return f"{d.day} {TH_MONTH_SHORT[d.month]} {d.year}"


def find_time_phrase(text: str) -> str | None:
    text = RE_PLATE_TOKEN.sub(" ", text)
    parts = []
    dp = RE_DAYPART.search(text)
    if dp:
        parts.append(dp.group(0))
    for rx in (RE_ROLLING, RE_CAL, RE_DATE_ISO, RE_DATE_TH, RE_DAY):
        m = rx.search(text)
        if m:
            parts.append(m.group(0))
            break
    return " ".join(parts) if parts else None


def normalize(phrase: str, now: datetime | None = None) -> TimeRange:
    now = (now or datetime.now(BKK)).astimezone(BKK)
    p = phrase.strip()
    daypart = RE_DAYPART.search(p)
    today = _day0(now)

    m = RE_ROLLING.search(p)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if n <= 0 or n > 400:
            raise TimeParseError("ช่วงเวลาย้อนหลังต้องอยู่ระหว่าง 1-400 หน่วย")
        delta = {"วัน": timedelta(days=n), "สัปดาห์": timedelta(weeks=n), "อาทิตย์": timedelta(weeks=n),
                 "เดือน": timedelta(days=30 * n), "ชั่วโมง": timedelta(hours=n), "ชม.": timedelta(hours=n)}[unit]
        return TimeRange(now - delta, now, f"{n} {unit}ล่าสุด")

    m = RE_CAL.search(p)
    if m:
        unit, which = m.group(1), m.group(2)
        if unit == "เดือน":
            first = today.replace(day=1)
            if which == "นี้":
                return TimeRange(first, now, "เดือนนี้")
            prev_last = first - timedelta(days=1)
            return TimeRange(prev_last.replace(day=1), first, "เดือนที่แล้ว")
        monday = today - timedelta(days=today.weekday())
        if which == "นี้":
            return TimeRange(monday, now, "สัปดาห์นี้")
        return TimeRange(monday - timedelta(days=7), monday, "สัปดาห์ที่แล้ว")

    day = None
    m = RE_DATE_ISO.search(p)
    if m:
        try:
            day = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=BKK)
        except ValueError:
            raise TimeParseError("วันที่ไม่ถูกต้อง")
    else:
        m = RE_DATE_TH.search(p)
        if m:
            try:
                day = datetime(now.year, _month_no(m.group(2)), int(m.group(1)), tzinfo=BKK)
            except ValueError:
                raise TimeParseError("วันที่ไม่ถูกต้อง")
            if day > now:  # "24 ธ.ค." said in October -> last year
                day = day.replace(year=now.year - 1)
        else:
            m = RE_DAY.search(p)
            if m:
                w = m.group(0)
                day = today - timedelta(days=2 if w == "เมื่อวานซืน" else 1 if w.startswith("เมื่อวาน") else 0)

    if day is None and daypart:  # "ช่วงบ่าย" alone -> today
        day = today
    if day is None:
        raise TimeParseError(f"ไม่เข้าใจช่วงเวลา '{phrase}'")

    day = _day0(day)
    if daypart:
        h0, h1 = DAYPARTS[daypart.group(1)]
        return TimeRange(day + timedelta(hours=h0), day + timedelta(hours=h1),
                         f"{fmt_date_th(day)} ช่วง{daypart.group(1)}")
    return TimeRange(day, day + timedelta(days=1), fmt_date_th(day))
