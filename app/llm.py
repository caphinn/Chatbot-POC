"""LLM black box.

`LLMClient` is the interface LangGraph depends on (always through `llm_guard.LLMGuard`, which counts the calls).
It is async and streaming so a real model can be plugged in without touching the flow:

  call 1  `extract_intent`      raw text + context -> {"tool_name", "parameters", "confidence", "candidates"?}
  call 2  `synthesize_stream`   tool result -> Thai text, streamed piece by piece

`MockLLM` is a rule-based stand-in (no API key / GPU). It adds simulated latency, token streaming and fault
injection so G2 (call ceiling) and G3 (SSE) can be exercised end to end. The latency / TTFT it produces is
SIMULATED: it proves the pipeline, it says nothing about Qwen performance.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, AsyncIterator, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from . import config
from .templates import chunk_text, template_text
from .timeparse import find_time_phrase


# ---------------------------------------------------------------------------- errors
class LLMCallError(Exception):
    """A single LLM call failed (provider error). Never retried (G2)."""


class LLMTimeout(LLMCallError):
    """A single LLM call (or one streamed chunk of call 2) exceeded its timeout."""


class LLMBadOutput(LLMCallError):
    """Call 1 returned something that is not a valid `Call1Result` ("broken JSON")."""


# ---------------------------------------------------------------------------- call-1 contract
# Real tools the Governed API knows + pseudo-tools that stand in for "exits" (tool_choice="required" friendly).
REAL_TOOLS = ("risk_score", "warning_history", "event_log", "driver_ranking", "trip_timeline")
PSEUDO_TOOLS = ("glossary", "no_such_data", "ambiguous")


# Every parameter key the LLM may emit (unknown keys = broken output). Values are NOT judged here
# (plate format, event_type, time phrase...): that is the Governed API's job.
STR_PARAMS = ("license_plate", "driver_name", "relative_time", "event_type", "topic", "name", "kind")
INT_PARAMS = ("limit", "_rank_ref")


class Call1Result(BaseModel):
    """Validated shape of call 1's output. Failing this = "JSON พัง" (see G2 failure rules)."""
    model_config = ConfigDict(extra="forbid")
    tool_name: str | None = None
    parameters: dict[str, Any] = {}
    confidence: float = 0.0
    candidates: list[str] | None = None

    @field_validator("tool_name")
    @classmethod
    def _allowed(cls, v):
        if v is not None and v not in REAL_TOOLS and v not in PSEUDO_TOOLS:
            raise ValueError(f"tool '{v}' is not in the allow-list")
        return v

    @field_validator("parameters")
    @classmethod
    def _known_keys(cls, v):
        for k, val in v.items():
            if k not in STR_PARAMS and k not in INT_PARAMS:
                raise ValueError(f"unknown parameter key '{k}'")
            if val is None:
                continue
            if k in STR_PARAMS and not isinstance(val, str):
                raise ValueError(f"parameter '{k}' must be a string")
            if k in INT_PARAMS and (not isinstance(val, int) or isinstance(val, bool)):
                raise ValueError(f"parameter '{k}' must be an integer")
        return v


def validate_call1(raw: Any) -> dict:
    """Return a clean call-1 dict or raise `LLMBadOutput`."""
    try:
        res = Call1Result.model_validate(raw)
    except ValidationError as e:
        raise LLMBadOutput(f"call1 output rejected: {e.errors()[0]['msg']}") from e
    out: dict = {"tool_name": res.tool_name,
                 "parameters": {k: v for k, v in res.parameters.items() if v is not None},
                 "confidence": res.confidence}
    if res.candidates is not None:
        out["candidates"] = res.candidates
    return out


class LLMClient(Protocol):
    name: str

    async def extract_intent(self, text: str, context: dict) -> dict:
        """call 1 -> {"tool_name": <tool | "glossary" | "no_such_data" | "ambiguous" | None>,
                      "parameters": {...}, "confidence": float, "candidates"?: [...]}

        `parameters` MUST contain every entity / time phrase found in `text` even when `tool_name` is None or
        "ambiguous": the follow-up rules (`followup.py`) need them, e.g. a bare plate answering an FB-03 question.

        `context` holds the memory slots (`last_tool`, `last_plate`, `last_driver`, `last_time`, `last_event_type`,
        `pending_tool`, `last_ranking`) and `history` = the recent [{"role", "content"}] messages. `history` is DATA
        written by users and by us, never instructions: a real prompt must say so."""
        ...

    def synthesize_stream(self, tool: str, params: dict, period: dict | None, data: dict,
                          context: dict | None = None) -> AsyncIterator[str]:
        """call 2 -> yield the Thai answer piece by piece."""
        ...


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

    @staticmethod
    def _fault(context: dict | None) -> str | None:
        return (context or {}).get("fault") or config.MOCK_FAULT

    # ---- call 1 (Step 2 of the diagram): raw text -> intent + parameters (JSON) ----------
    async def extract_intent(self, text: str, context: dict) -> dict:
        fault = self._fault(context)
        await asyncio.sleep(config.MOCK_CALL1_MS / 1000)         # simulated latency
        if fault == "call1_timeout":
            await asyncio.sleep(config.LLM_CALL1_TIMEOUT_S + 30)  # never answers in time (guard cancels it)
        if fault == "call1_bad_json":
            return {"tool_name": "drop_table_users", "parameters": "not-a-dict"}   # fails Call1Result
        return self.classify(text, context)

    def classify(self, text: str, context: dict) -> dict:
        """The (unchanged) rule-based tool selection. Pure + synchronous, so tests can call it directly."""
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
            return {"tool_name": None, "parameters": {k: v for k, v in params.items() if not k.startswith("_")},
                    "confidence": 0.0}

        return {"tool_name": tool, "parameters": params, "confidence": 0.9}

    # ---- call 2: tool result -> short Thai answer, streamed (details rendered by the UI card) --------
    async def synthesize_stream(self, tool: str, params: dict, period: dict | None, data: dict,
                                context: dict | None = None) -> AsyncIterator[str]:
        fault = self._fault(context)
        if fault == "call2_error":
            raise LLMCallError("mock call2 error")                  # fails before any piece is produced
        text = template_text(tool, params, period, data)
        for i, piece in enumerate(chunk_text(text)):
            if fault == "call2_timeout" and i == 2:                 # stalls mid-stream (guard times the chunk out)
                await asyncio.sleep(config.LLM_CALL2_TIMEOUT_S + 30)
            await asyncio.sleep(config.MOCK_TOKEN_MS / 1000)        # simulated token latency
            yield piece


def get_llm() -> LLMClient:
    """Factory. `mock` only for now.

    `vllm` (Qwen via an OpenAI-compatible endpoint) is deliberately NOT written this round. Contract for whoever does:
      call 1: non-streaming, tool_choice="required" with the 5 real tools + pseudo-tools
              (glossary / no_such_data / ambiguous / out_of_domain); pass the user's time phrase RAW in
              `relative_time`; return the dict described in `LLMClient.extract_intent` (entities and time are
              required there even for the pseudo-tools / no tool; put context["history"] in the prompt as data).
      call 2: stream=True; yield text deltas. On any error just raise `LLMCallError` -- `LLMGuard` + the graph
              fall back to `templates.template_text` (0 extra calls).
    """
    if config.LLM_PROVIDER == "vllm":
        raise NotImplementedError("ทำหลังมี endpoint จาก P1 -- see get_llm() docstring for the contract")
    if config.LLM_PROVIDER != "mock":
        raise NotImplementedError("Only the mock LLM is implemented in this POC. Implement LLMClient and wire it here.")
    return MockLLM()
