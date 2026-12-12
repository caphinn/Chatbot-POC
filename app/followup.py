"""Follow-up detector + slot inheritance rules (R1-R3, R5). Rule-based code only: no LLM call, no I/O.

Priority (plan §5.3): (1) what the user typed in THIS message always wins -> (2) inherit from a slot only when the text
has a marker -> (3) no marker, no inheritance (falls to FB-03 as before).

The Thai marker word lists are a PLACEHOLDER (DEC-07): they start from the use-case / taxonomy examples and do not
claim to be complete. A phrase they miss falls back to asking the user, never to guessing.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from .timeparse import (RE_CAL, RE_DATE_ISO, RE_DATE_TH, RE_DAY, RE_DAYPART, RE_PLATE_TOKEN as RE_PLATE, RE_ROLLING,
                        find_time_phrase)

ENTITY_SLOTS = {"license_plate": "last_plate", "driver_name": "last_driver"}
NO_ENTITY_TOOLS = ("driver_ranking",)
# call-1 results that mean "no real tool was chosen"
NO_TOOL = (None, "ambiguous")

RE_ENTITY_REF = re.compile(r"(?:รถ)?คันเดิม|คนเดิม|คันนั้น|คนนั้น|คันนี้|คนนี้|ทะเบียนเดิม|รถเดิม")
RE_CORRECTION = re.compile(r"ไม่ใช่|หมายถึง|ขอแก้|แก้เป็น|เปลี่ยนเป็น")
RE_AND_WHAT_ABOUT = re.compile(r"^(?:แล้ว|ขอแล้ว).*(?:ล่ะ|หล่ะ|หละ|ละ)(?:ครับ|คับ|ค่ะ|คะ|จ้ะ|อ่ะ)?[\s?？]*$")
RE_LOOK_BACK = re.compile(r"^(?:ขอ)?(?:ดู)?ย้อนหลัง")
RE_BARE_DURATION = re.compile(r"(\d+)\s*(วัน|สัปดาห์|อาทิตย์|เดือน|ชั่วโมง|ชม\.)")

# words that carry no topic of their own (longest first so that e.g. "ย้อนหลัง" goes before shorter pieces)
FRAME_WORDS = sorted(
    ["แล้ว", "ล่ะ", "หล่ะ", "หละ", "ละ", "ครับ", "คับ", "ค่ะ", "คะ", "นะ", "จ้ะ", "อ่ะ", "ของ", "ใน", "ขอ", "ดู", "ย้อนหลัง",
     "ที่ผ่านมา", "ล่าสุด", "ทะเบียน", "คนขับ", "ชื่อ", "คือ", "เป็น", "ช่วง", "ด้วย", "หน่อย", "เอา", "รถ", "คัน", "เลย",
     "อีก", "ถ้า", "เมื่อ", "วันที่"], key=len, reverse=True)


def find_time(text: str) -> str | None:
    """Time phrase typed in this message. A bare duration ("แล้ว 30 วันล่ะ") becomes "30 วันล่าสุด"."""
    phrase = find_time_phrase(text)
    text = RE_PLATE.sub(" ", text)
    if any(rx.search(text) for rx in (RE_ROLLING, RE_CAL, RE_DATE_ISO, RE_DATE_TH, RE_DAY)):
        return phrase
    bare = RE_BARE_DURATION.search(text)
    if bare:
        rolling = f"{bare.group(1)} {bare.group(2)}ล่าสุด"
        daypart = RE_DAYPART.search(text)
        return f"{daypart.group(0)} {rolling}" if daypart else rolling
    return phrase


def residue(text: str, values: tuple = ()) -> str:
    """What is left after removing entities, time, references and frame words. "" = the message has no topic of its own."""
    s = text
    for v in values:
        if isinstance(v, str) and v:
            s = s.replace(v, " ")
    for rx in (RE_PLATE, RE_ENTITY_REF, RE_ROLLING, RE_CAL, RE_DATE_ISO, RE_DATE_TH, RE_DAY, RE_BARE_DURATION,
               RE_DAYPART):
        s = rx.sub(" ", s)
    for w in FRAME_WORDS:
        s = s.replace(w, " ")
    return re.sub(r"[\s?？!.,…]+", "", s)


def detect(text: str) -> dict[str, bool]:
    t = text.strip()
    return {
        "entity_ref": bool(RE_ENTITY_REF.search(t)),
        # "แล้ว…ล่ะ" / "ขอย้อนหลัง…" with no word naming a tool or topic ("แล้วอากาศล่ะ" does not count)
        "topic_omitted": bool(RE_AND_WHAT_ABOUT.search(t) or RE_LOOK_BACK.search(t)) and not residue(t),
        "correction": bool(RE_CORRECTION.search(t)),
    }


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def is_typed(value: Any, text: str) -> bool:
    return isinstance(value, str) and bool(value.strip()) and _norm(value) in _norm(text)


def inherit_entity(params: dict, state: Mapping, text: str) -> tuple[dict, dict, list]:
    """Entity typed now wins; otherwise take `last_plate` / `last_driver`.

    Returns (params, inherited {param: slot}, conflicts). A value the LLM produced that the user did NOT type loses to
    the slot (DEC-20), and is dropped when there is no slot to back it up: the difference is reported in `conflicts`.
    """
    llm = {k: params[k] for k in ENTITY_SLOTS if params.get(k)}
    typed = {k: v for k, v in llm.items() if is_typed(v, text)}
    rest = {k: v for k, v in params.items() if k not in ENTITY_SLOTS}
    slot = {} if typed else {k: state.get(s) for k, s in ENTITY_SLOTS.items() if state.get(s)}
    used = typed or slot
    conflicts = [{"param": k, "llm": v, "used": used.get(k)} for k, v in llm.items() if used.get(k) != v]
    return {**rest, **used}, {k: ENTITY_SLOTS[k] for k in slot}, conflicts


def inherit_time(params: dict, state: Mapping, text: str) -> tuple[dict, dict]:
    """Time typed now wins; otherwise `last_time`."""
    value = find_time(text)
    if not value and is_typed(params.get("relative_time"), text):
        value = params["relative_time"]
    if value:
        return {**params, "relative_time": value}, {}
    if state.get("last_time"):
        return {**params, "relative_time": state["last_time"]}, {"relative_time": "last_time"}
    return params, {}


def _fill_pending(text: str, tool: str | None, params: dict, state: Mapping, flags: dict) -> dict | None:
    """R5: does this message supply at least one field that FB-03 asked for? Returns the merged call, or None."""
    pending = state.get("pending_tool")
    if not pending or tool not in (*NO_TOOL, pending["tool"]):
        return None
    missing = pending.get("missing") or []
    given = {k: v for k, v in params.items() if not k.startswith("_")}
    inherited: dict = {}
    conflicts: list = []
    if flags["entity_ref"] and "identity" in missing:                # "คันเดิม" answering the FB-03 question
        given, inherited, conflicts = inherit_entity(given, state, text)
    if "relative_time" in missing:
        value = find_time(text)
        if value:
            given["relative_time"] = value
    fills = (("identity" in missing and any(given.get(k) for k in ENTITY_SLOTS))
             or ("relative_time" in missing and given.get("relative_time")))
    # Stricter than the plan: when call 1 chose no tool, the message must be a bare answer. Without this,
    # "วันนี้อากาศเป็นไง" would count as answering a pending "which time range?" question.
    if not fills or (tool in NO_TOOL and residue(text, tuple(given.values()))):
        return None
    base = {k: v for k, v in pending.get("params", {}).items() if k not in ENTITY_SLOTS or not any(
        given.get(e) for e in ENTITY_SLOTS)}
    merged = {**base, **given}
    inherited.update({k: "pending_tool" for k in base if k not in given})
    return {"tool": pending["tool"], "params": merged, "inherited": {"tool_name": "pending_tool", **inherited},
            "conflicts": conflicts, "rule": "R5", "pending": {**pending, "params": merged}}


def route_followup(text: str, tool: str | None, params: dict, state: Mapping) -> dict:
    """Rules that have to run before routing, because call 1 may have chosen no tool (R5, R3, R2).

    Returns {"tool", "params", "rule" (None = untouched), "inherited", "conflicts", "pending"}. `pending` is the new
    value of `pending_tool`: kept (with the merged params) only when this message filled a missing field (DEC-03).
    """
    flags = detect(text)
    filled = _fill_pending(text, tool, params, state, flags)
    if filled:
        return filled
    out = {"tool": tool, "params": params, "rule": None, "inherited": {}, "conflicts": [], "pending": None}
    last = state.get("last_tool")
    if not last or tool in ("glossary", "no_such_data"):
        return out

    typed_entity = any(is_typed(params.get(k), text) for k in ENTITY_SLOTS)
    # R3 correction: "ไม่ใช่ ทะเบียน X" -> same tool and time, entity replaced. Two plates in one message: do not guess.
    if flags["correction"] and typed_entity and last not in NO_ENTITY_TOOLS and len(set(RE_PLATE.findall(text))) <= 1:
        rule, new_tool = "R3", (last if tool in NO_TOOL else tool)
    # R2 omitted topic: "แล้วเมื่อวานล่ะ" -> same tool, same entity, new time if one was typed
    elif flags["topic_omitted"] and tool in NO_TOOL:
        rule, new_tool = "R2", last
    else:
        return out

    new = {k: v for k, v in params.items() if not k.startswith("_")}
    inherited = {"tool_name": "last_tool"} if new_tool == last and tool != last else {}
    conflicts: list = []
    if new_tool not in NO_ENTITY_TOOLS:
        new, entity_from, conflicts = inherit_entity(new, state, text)
        inherited.update(entity_from)
    new, time_from = inherit_time(new, state, text)
    inherited.update(time_from)
    if new_tool == "event_log" and last == "event_log" and not new.get("event_type") and state.get("last_event_type"):
        new["event_type"] = state["last_event_type"]
        inherited["event_type"] = "last_event_type"
    return {"tool": new_tool, "params": new, "rule": rule, "inherited": inherited, "conflicts": conflicts,
            "pending": None}
