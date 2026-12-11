"""LangGraph conversation flow (async, streaming).

  START -> extract_intent -+-> (no tool)   -> fallback_gate
                           +-> (ambiguous) -> fallback_gate          (also: call 1 failed -> FB-02, see G2)
                           +-> resolve_context -> call_tool -+-> ok -> build_card -> synthesize -> END
                                                             +-> missing/invalid/forbidden/empty/upstream_error -> fallback_gate
  fallback_gate -> fb_defer | fb_out_of_domain | fb_ambiguous | fb_missing | fb_no_data | fb_rejected -> END
  extract_intent -> glossary (static text about the data / risk score / levels)      -> END   (no Governed API)
  extract_intent -> fb_no_such_data (FB-06: topic the dataset does not have)          -> END   (not counted in FB-05)
  call_tool -> fb_unavailable (FB-07: Governed API down / timeout / 5xx)              -> END   (bypasses fallback_gate: not counted in FB-05)

Streaming (G3): nodes emit `status` / `card` / `token` / `error` through LangGraph's `custom` stream (StreamWriter);
the `fallback` event is derived from the `updates` of the fb_* / glossary nodes. `turn_events()` is the single
async generator behind both the SSE endpoint and the JSON endpoint.

LLM access (G2): nodes reach an LLM ONLY through `guard` (LLMGuard), which counts every call against the turn's
`TurnBudget` (<= LLM_CALL_BUDGET). No node holds an LLM client directly.

State is kept per thread by the checkpointer from `chat_db` (AsyncPostgresSaver; fail_count + last_ranking give the bot memory).
"""
from __future__ import annotations

import asyncio
from typing import Any, TypedDict
import logging
import sys
import uuid

# Ensure UTF-8 and basicConfig exist so logs print to terminal even outside FastAPI
if not logging.getLogger().handlers:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter

from . import chat_db, config, governed_client
from .events import fallback_payload
from .governed_api import FIELD_HELP, TOOLS, Forbidden, InvalidParam, MissingParams
from .governed_client import GovernedUnavailable
from .llm import LLMBadOutput, LLMCallError, LLMTimeout, get_llm
from .llm_guard import LLMBudgetExceeded, LLMGuard, TurnBudget, get_budget
from . import knowledge
from .scenarios import FALLBACKS, GUARDS, USE_CASES, examples, sample_context
from .templates import chunk_text, template_text

logger = logging.getLogger("app.graph")
guard = LLMGuard(get_llm())          # the only way nodes reach an LLM
GRAPH = None                          # compiled in startup() (needs the async checkpointer)

DEFAULT_CANDIDATES = ["risk_score", "warning_history", "event_log"]


class ChatState(TypedDict, total=False):
    # input
    user_text: str
    role: str
    # per-turn working fields
    intent: dict
    tool_call: dict
    result: dict
    status: str            # ok | ood | ambiguous | glossary | nosuch | pending | missing | invalid | forbidden | empty | upstream_error
    detail: dict
    reply: dict
    trace: list
    unresolved_rank: int | None
    llm_calls: int
    # memory across turns
    fail_count: int
    last_ranking: list
    last_time: str


def _t(state: ChatState, node: str, detail: Any) -> list:
    return [*state.get("trace", []), {"node": node, "detail": detail}]


def _gov_mode() -> str:
    return config.GOVERNED_MODE


def _rc(run_config: RunnableConfig, key: str, default: Any = None) -> Any:
    return (run_config.get("configurable") or {}).get(key, default)


# ------------------------------------------------------------------------------ nodes
async def extract_intent(state: ChatState, config: RunnableConfig, writer: StreamWriter) -> dict:  # noqa: F811 (LangGraph needs this name)
    budget = get_budget(config)
    ctx = {"last_ranking": state.get("last_ranking"), "fault": _rc(config, "fault")}
    llm_error = None
    try:
        intent = await guard.call1(budget, state["user_text"], ctx)
    except LLMBudgetExceeded:
        llm_error = "budget_exceeded"
    except LLMBadOutput as e:                       # broken JSON: no retry -> FB-02 (no error event, see plan §4.2)
        llm_error = "bad_json"
        logger.warning(f"[LangGraph] extract_intent -> call 1 returned invalid output: {e}")
    except LLMTimeout as e:
        llm_error = "timeout"
        logger.warning(f"[LangGraph] extract_intent -> call 1 timed out: {e}")
        writer({"event": "error", "code": "LLM_TIMEOUT", "text": "ระบบ AI ตอบช้าเกินกำหนด ลองถามใหม่อีกครั้งครับ"})
    except LLMCallError as e:
        llm_error = "error"
        logger.warning(f"[LangGraph] extract_intent -> call 1 failed: {e}")
        writer({"event": "error", "code": "LLM_ERROR", "text": "ระบบ AI ขัดข้องชั่วคราว ลองถามใหม่อีกครั้งครับ"})
    if llm_error:
        # Plan §4.2 (provisional, see Open Questions): call 1 failure -> status 'ambiguous' -> FB-02 (counts toward FB-05)
        intent = {"tool_name": "ambiguous", "parameters": {}, "candidates": DEFAULT_CANDIDATES, "confidence": 0.0}

    tc = {"tool_name": intent["tool_name"], "parameters": intent.get("parameters", {})}
    status = {None: "ood", "ambiguous": "ambiguous", "glossary": "glossary", "no_such_data": "nosuch"}.get(intent["tool_name"])
    logger.info(f"[LangGraph] extract_intent -> tool='{intent['tool_name']}', params={tc['parameters']}, confidence={intent.get('confidence')}"
                + (f", llm_error={llm_error}" if llm_error else ""))
    detail = {"llm": guard.name, "tool_call": tc, "confidence": intent.get("confidence")}
    if llm_error:
        detail["llm_error"] = f"llm_error:{llm_error}"
    out = {"intent": intent, "tool_call": tc, "reply": None, "result": None, "detail": {}, "unresolved_rank": None,
           "llm_calls": budget.used,
           "trace": [{"node": "LangGraph · extract_intent", "detail": detail}]}
    out["status"] = status or "pending"
    return out


def route_after_intent(state: ChatState) -> str:
    dest = {"ood": "fallback_gate", "ambiguous": "fallback_gate", "glossary": "glossary",
            "nosuch": "fb_no_such_data"}.get(state["status"], "resolve_context")
    logger.info(f"[LangGraph] route_after_intent -> '{dest}' (status='{state['status']}')")
    return dest


def resolve_context(state: ChatState) -> dict:
    tc = state["tool_call"]
    params = dict(tc["parameters"])
    rank_ref = params.pop("_rank_ref", None)
    unresolved = None
    note = None
    if rank_ref is not None:
        ranking = state.get("last_ranking") or []
        hit = next((r for r in ranking if r["rank"] == rank_ref), None)
        if hit:
            params["driver_name"] = hit["driver_name"]
            params.pop("license_plate", None)
            if not params.get("relative_time") and state.get("last_time"):
                params["relative_time"] = state["last_time"]
            note = f"'อันดับ {rank_ref}' → {hit['driver_name']} (จาก leaderboard ก่อนหน้า) · เวลา '{params.get('relative_time')}'"
            logger.info(f"[LangGraph] resolve_context -> resolved rank {rank_ref} to driver='{hit['driver_name']}'")
        else:
            unresolved = rank_ref
            note = f"'อันดับ {rank_ref}' แต่ไม่มี leaderboard ก่อนหน้าใน session"
            logger.warning(f"[LangGraph] resolve_context -> cannot resolve rank {rank_ref} (no previous leaderboard in session)")
    else:
        logger.info("[LangGraph] resolve_context -> no context needed")
    return {"tool_call": {"tool_name": tc["tool_name"], "parameters": params}, "unresolved_rank": unresolved,
            "trace": _t(state, "LangGraph · resolve_context", note or "no context needed")}


async def call_tool(state: ChatState, config: RunnableConfig, writer: StreamWriter) -> dict:  # noqa: F811
    tc = state["tool_call"]
    role = state.get("role", "manager")
    writer({"event": "status", "stage": "fetching", "tool": tc["tool_name"]})
    logger.info(f"[LangGraph] call_tool -> invoking Governed API '{tc['tool_name']}' (role={role}, mode={_gov_mode()})")
    try:
        res = await governed_client.call_tool(
            tc["tool_name"], tc["parameters"], role=role, user_id=_rc(config, "user_id", "poc-user"),
            request_id=_rc(config, "request_id", ""), thread_id=_rc(config, "thread_id", ""),
            fault=_rc(config, "gov_fault"))
    except MissingParams as e:
        logger.warning(f"[LangGraph] call_tool -> Governed API rejected (MissingParams: {e.fields})")
        return {"status": "missing", "detail": {"fields": e.fields},
                "trace": _t(state, "Governed API", {"rejected": "missing_param", "fields": e.fields})}
    except InvalidParam as e:
        logger.warning(f"[LangGraph] call_tool -> Governed API rejected (InvalidParam {e.code}: {e.message})")
        return {"status": "invalid", "detail": {"message": e.message, "code": e.code},
                "trace": _t(state, "Governed API", {"rejected": e.code, "message": e.message})}
    except Forbidden as e:
        logger.warning(f"[LangGraph] call_tool -> Governed API rejected (Forbidden: {e.message})")
        return {"status": "forbidden", "detail": {"message": e.message},
                "trace": _t(state, "Governed API", {"rejected": "RBAC", "message": e.message})}
    except GovernedUnavailable as e:
        logger.error(f"[LangGraph] call_tool -> Governed API unavailable ({e})")
        return {"status": "upstream_error", "detail": {"message": str(e)},
                "trace": _t(state, "Governed API", {"rejected": "UPSTREAM_ERROR", "message": str(e)})}
    payload = {"tool": res["tool"], "params": res["params"], "period": res["period"], "empty": res["empty"],
               "data": res["data"], "plate_known": res.get("plate_known")}
    trace = _t(state, "Governed API", {"pipeline": res.get("pipeline"), "normalized_params": res["params"],
                                       "period": res["period"], "empty": res["empty"]})
    status = "empty" if res["empty"] else "ok"
    logger.info(f"[LangGraph] call_tool -> Governed API returned status='{status}' (empty={res['empty']})")
    return {"status": status, "result": payload, "trace": trace}


def route_after_tool(state: ChatState) -> str:
    if state["status"] == "ok":
        dest = "build_card"
    elif state["status"] == "upstream_error":
        dest = "fb_unavailable"          # FB-07: skips fallback_gate, so fail_count is neither incremented nor reset
    else:
        dest = "fallback_gate"
    logger.info(f"[LangGraph] route_after_tool -> '{dest}' (status='{state['status']}')")
    return dest


def build_card(state: ChatState, writer: StreamWriter) -> dict:
    """Code, not LLM: result -> UI component + chips + memory. Emits `card` BEFORE call 2, and updates memory here so
    the card / memory stay correct even if call 2 fails."""
    r = state["result"]
    uc = next((k for k, v in USE_CASES.items() if v["tool"] == r["tool"]), None)
    comp = {"type": {"risk_score": "stat_tile", "warning_history": "alert_list", "event_log": "event_log",
                     "driver_ranking": "ranking", "trip_timeline": "timeline"}[r["tool"]],
            "params": r["params"], "period": r["period"], **r["data"]}
    logger.info(f"[LangGraph] build_card -> component='{comp['type']}', use_case='{uc}'")
    memory: dict = {"fail_count": 0}
    if r["tool"] == "driver_ranking":
        memory["last_ranking"] = [{"rank": x["rank"], "driver_name": x["driver_name"],
                                   "license_plate": x["license_plate"]} for x in r["data"]["ranking"]]
        memory["last_time"] = state["tool_call"]["parameters"].get("relative_time")
    follow = []
    if r["tool"] == "driver_ranking":
        follow = [{"label": "อันดับ 1 มีปัญหาอะไรบ้าง", "text": "อันดับ 1 มีปัญหาอะไรบ้าง"}]
    use_case = {"id": uc, **USE_CASES[uc]} if uc else None
    reply = {"text": "", "component": comp, "chips": follow, "fallback": None, "use_case": use_case, "degraded": False}
    writer({"event": "card", "component": comp, "chips": follow, "use_case": use_case})
    return {"reply": reply, **memory, "trace": _t(state, "LangGraph · build_card", f"UI component '{comp['type']}' (code, 0 LLM call)")}


async def synthesize(state: ChatState, config: RunnableConfig, writer: StreamWriter) -> dict:  # noqa: F811
    """Call 2 only: stream the Thai answer. If it fails, use the deterministic template (card already sent)."""
    r = state["result"]
    budget = get_budget(config)
    ctx = {"fault": _rc(config, "fault")}
    streamed: list[str] = []
    degraded = False
    reason = None
    try:
        async for chunk in guard.call2_stream(budget, r["tool"], r["params"], r["period"], r["data"], ctx):
            streamed.append(chunk)
            writer({"event": "token", "delta": chunk})
        text = "".join(streamed)
        if not text.strip():
            raise LLMBadOutput("call2 produced an empty answer")
    except Exception as e:                           # CancelledError is a BaseException: it still propagates
        degraded, reason = True, f"{type(e).__name__}: {e}"
        logger.warning(f"[LangGraph] synthesize -> call 2 failed ({reason}); using template text")
        text = template_text(r["tool"], r["params"], r["period"], r["data"])
        if not streamed:                             # nothing sent yet -> stream the template instead
            for piece in chunk_text(text):
                writer({"event": "token", "delta": piece})
    logger.info(f"[LangGraph] synthesize -> {len(text)} chars, degraded={degraded}, llm_calls={budget.used}")
    reply = {**state["reply"], "text": text, "degraded": degraded}
    detail = {"llm": guard.name, "llm_calls": budget.used, "degraded": degraded}
    if reason:
        detail["call2_error"] = reason
        detail["partial_chars_streamed"] = sum(len(c) for c in streamed)
    return {"reply": reply, "llm_calls": budget.used, "trace": _t(state, "LangGraph · synthesize", detail)}


# ---- fallbacks ---------------------------------------------------------------------------
def fallback_gate(state: ChatState) -> dict:
    n = state.get("fail_count", 0) + 1
    logger.info(f"[LangGraph] fallback_gate -> status='{state['status']}', consecutive_fallbacks={n}/{config.FALLBACK_DEFER_THRESHOLD}")
    return {"fail_count": n, "trace": _t(state, "LangGraph · fallback_gate",
                                         {"status": state["status"], "consecutive_fallbacks": n,
                                          "defer_threshold": config.FALLBACK_DEFER_THRESHOLD})}


def route_fallback(state: ChatState) -> str:
    if state["fail_count"] >= config.FALLBACK_DEFER_THRESHOLD:
        dest = "fb_defer"
    else:
        dest = {"ood": "fb_out_of_domain", "ambiguous": "fb_ambiguous", "missing": "fb_missing",
                "empty": "fb_no_data", "invalid": "fb_rejected", "forbidden": "fb_rejected"}[state["status"]]
    logger.info(f"[LangGraph] route_fallback -> '{dest}'")
    return dest


def _fb(fid: str) -> dict:
    return {"id": fid, **FALLBACKS[fid]}


def _chip(label: str, text: str) -> dict:
    return {"label": label, "text": text}


def fb_out_of_domain(state: ChatState) -> dict:
    logger.info("[LangGraph] Rendered FB-01 (Out of domain)")
    ex = examples()
    text = ("เรื่องนี้อยู่นอกขอบเขตที่ผมช่วยได้ครับ ผมช่วยได้เฉพาะข้อมูลคนขับ/ความเสี่ยงของกองรถ "
            "เช่น ดู risk score, ดูประวัติแจ้งเตือน หรือจัดอันดับคนขับ — สนใจเรื่องไหนครับ")
    chips = [_chip("ดู risk score", ex["risk_score"]), _chip("ดูประวัติการเตือน", ex["warning_history"]),
             _chip("จัดอันดับคนขับ", ex["driver_ranking"]), _chip("อื่น ๆ", "อื่น ๆ")]
    return {"reply": {"text": text, "component": None, "chips": chips, "fallback": _fb("FB-01")},
            "trace": _t(state, "fb_out_of_domain", "strategy=Options (max 4 + 'อื่น ๆ')")}


def fb_ambiguous(state: ChatState) -> dict:
    logger.info("[LangGraph] Rendered FB-02 (Ambiguous query)")
    p = state["tool_call"]["parameters"]
    plate = p.get("license_plate") or sample_context()["plate"]
    time = p.get("relative_time") or "52 วันล่าสุด"
    ex = examples(plate, time)
    text = f"ทะเบียน {plate} อยากดูข้อมูลด้านไหนครับ: 1) risk score 2) ประวัติการเตือน 3) เหตุการณ์ที่ตรวจจับได้"
    chips = [_chip("1) risk score", ex["risk_score"]), _chip("2) ประวัติการเตือน", ex["warning_history"]),
             _chip("3) เหตุการณ์ที่ตรวจจับ", ex["event_log"]), _chip("อื่น ๆ", "อื่น ๆ")]
    return {"reply": {"text": text, "component": None, "chips": chips, "fallback": _fb("FB-02")},
            "trace": _t(state, "fb_ambiguous", {"candidates": state["intent"].get("candidates")})}


def fb_missing(state: ChatState) -> dict:
    tool = state["tool_call"]["tool_name"]
    fields = state["detail"]["fields"]
    logger.info(f"[LangGraph] Rendered FB-03 (Missing parameters: {fields})")
    items = [f"({i}) {FIELD_HELP[f][0]} {FIELD_HELP[f][1]}" for i, f in enumerate(fields, 1)]
    lead = ""
    if state.get("unresolved_rank"):
        lead = f"ยังไม่ทราบว่า 'อันดับ {state['unresolved_rank']}' หมายถึงใคร (ยังไม่มี leaderboard ในบทสนทนานี้) "
    text = (f"{lead}อยากดู {TOOLS[tool]['label']} แต่ยังขาดข้อมูล {len(fields)} อย่างครับ: " + " ".join(items) +
            " — บอกเพิ่มได้เลยครับ (ถามรวมครั้งเดียว ไม่ต้องตอบทีละข้อ)")
    chips = [_chip("ลองตัวอย่าง", examples()[tool])]
    return {"reply": {"text": text, "component": None, "chips": chips, "fallback": _fb("FB-03"),
                      "missing": fields},
            "trace": _t(state, "fb_missing", "Governed API schema error → specific, human-readable message (no raw error)")}


def fb_no_data(state: ChatState) -> dict:
    r = state["result"]
    p = r["params"]
    who = p.get("license_plate") or p.get("driver_name")
    lbl = r["period"]["label"]
    ctx = sample_context()
    logger.info(f"[LangGraph] Rendered FB-04 (No data found, who='{who}', plate_known={r['plate_known']})")
    if r["plate_known"] is False:
        body = f"ไม่พบข้อมูลของ {who} ในระบบครับ อาจพิมพ์ทะเบียนคลาดเคลื่อน หรือรถคันนี้ยังไม่ถูกเชื่อมกับระบบ ลองตรวจทะเบียนอีกครั้ง"
        chips = [_chip(f"ลองทะเบียน {ctx['plate']}", examples(ctx["plate"], "52 วันล่าสุด")[r["tool"]])]
    else:
        body = (f"ไม่พบข้อมูล{TOOLS[r['tool']]['label']}ของ {who} ในช่วง {lbl} ครับ อาจเป็นเพราะยังไม่มีทริปในช่วงนี้ "
                f"หรือข้อมูลยังไม่ถูกประมวลผล ลองขยายช่วงเวลาดูไหมครับ เช่น 52 วันล่าสุด")
        chips = [_chip("ขยายเป็น 52 วันล่าสุด", examples(p.get("license_plate"), "52 วันล่าสุด")[r["tool"]]
                       if p.get("license_plate") else examples()[r["tool"]])]
    comp = {"type": "empty_state", "title": "ไม่พบข้อมูล", "body": body}
    return {"reply": {"text": body.split(" ลอง")[0], "component": comp, "chips": chips, "fallback": _fb("FB-04")},
            "trace": _t(state, "fb_no_data", {"plate_known": r["plate_known"]})}


def fb_unavailable(state: ChatState) -> dict:
    """FB-07 (plan Q1): the Governed API could not be reached / timed out / returned 5xx. Not a user mistake and a Dashboard
    defer would not help while the data service is down -> reached directly from call_tool (never through fallback_gate), so
    fail_count is left untouched. The raw error stays in the trace/log only."""
    msg = state.get("detail", {}).get("message")
    logger.warning(f"[LangGraph] Rendered FB-07 (System unavailable: {msg})")
    text = "ขออภัยครับ ระบบข้อมูลไม่พร้อมใช้งานในขณะนี้ ไม่ใช่เพราะคำถามของคุณ — รอสักครู่แล้วลองถามใหม่อีกครั้งได้เลยครับ"
    comp = {"type": "empty_state", "title": "ระบบไม่พร้อมใช้งาน", "body": text}
    chips = [_chip("ลองใหม่", state["user_text"])]
    return {"reply": {"text": text, "component": comp, "chips": chips, "fallback": _fb("FB-07")},
            "trace": _t(state, "fb_unavailable", {"counted_in_FB05": False, "reason": msg})}


def fb_rejected(state: ChatState) -> dict:
    d = state["detail"]
    forb = state["status"] == "forbidden"
    gid = "GR-02" if forb else "GR-01"
    logger.info(f"[LangGraph] Rendered {gid} (Rejected: {d.get('message')})")
    text = (f"ขออภัยครับ {d['message']}" if forb else f"ขออภัยครับ ไม่สามารถดำเนินการได้: {d['message']}")
    chips = [] if forb else [_chip("ลองตัวอย่าง", examples()[state["tool_call"]["tool_name"]])]
    if forb:
        chips = [_chip("ดู risk score แทน", examples()["risk_score"])]
    return {"reply": {"text": text, "component": None, "chips": chips,
                      "fallback": {"id": gid, **GUARDS[gid]}},
            "trace": _t(state, "fb_rejected", "Governed API rejection → friendly message (raw error never shown)")}


def fb_no_such_data(state: ChatState) -> dict:
    """FB-06. Deliberately does NOT touch fail_count (D-15): a clear 'we do not have this' answer is not a failure."""
    p = state["tool_call"]["parameters"]
    topic, name, kind = p["topic"], p["name"], p["kind"]
    logger.info(f"[LangGraph] Rendered FB-06 (No such data: topic='{topic}', kind='{kind}')")
    c = sample_context()
    ex = examples()
    text = knowledge.no_such_data_text(topic, name, kind)
    if kind == "closest":
        chips = [_chip("ดูเหตุการณ์ความเหนื่อยล้า", f"ทะเบียน {c['plate']} ความเหนื่อยล้ากี่ครั้งใน 52 วันล่าสุด"),
                 _chip("ตอบเรื่องอะไรได้บ้าง", "ตอบเรื่องอะไรได้บ้าง")]
    else:
        chips = [_chip("ตอบเรื่องอะไรได้บ้าง", "ตอบเรื่องอะไรได้บ้าง"), _chip("ดู risk score", ex["risk_score"]),
                 _chip("ดูจำนวนเหตุการณ์", ex["event_log"])]
    return {"reply": {"text": text, "component": None, "chips": chips, "fallback": _fb("FB-06")},
            "trace": _t(state, "fb_no_such_data", {"topic": topic, "kind": kind, "counted_in_FB05": False})}


def glossary(state: ChatState) -> dict:
    """Static explanation (data origin, risk score, levels, supported topics). No data access -> no Governed API."""
    topic = state["tool_call"]["parameters"]["topic"]
    logger.info(f"[LangGraph] Rendered glossary (topic='{topic}')")
    k = knowledge.glossary(topic)
    comp = {"type": "info_card", "title": k["title"], "body": k["body"]}
    chips = [_chip("ตอบเรื่องอะไรได้บ้าง", "ตอบเรื่องอะไรได้บ้าง")] if topic != "supported" else \
        [_chip("ดู risk score", examples()["risk_score"]), _chip("จัดอันดับคนขับ", examples()["driver_ranking"])]
    return {"reply": {"text": k["text"], "component": comp, "chips": chips, "fallback": None, "use_case": None},
            "fail_count": 0, "trace": _t(state, "glossary", {"topic": topic, "data_access": False})}


def fb_defer(state: ChatState) -> dict:
    logger.info("[LangGraph] Rendered FB-05 (Defer threshold reached)")
    text = "ผมยังช่วยตอบคำถามนี้ไม่ได้ครับ ลองดูข้อมูลโดยตรงที่หน้า Dashboard หรือติดต่อทีม Data ได้ครับ"
    comp = {"type": "defer_card", "title": "ลองช่องทางอื่น", "body": text,
            "links": [{"label": "เปิดหน้า Dashboard", "url": config.DASHBOARD_URL}],
            "contact": "ทีม Data / IT: data-team@example.com (placeholder)"}
    return {"reply": {"text": text, "component": comp, "chips": [], "fallback": _fb("FB-05")},
            "fail_count": 0,
            "trace": _t(state, "fb_defer", f"{config.FALLBACK_DEFER_THRESHOLD} consecutive fallbacks → Defer; counter reset")}



# ------------------------------------------------------------------------------ build
FALLBACK_NODES = frozenset({"fb_out_of_domain", "fb_ambiguous", "fb_missing", "fb_no_data", "fb_rejected", "fb_defer",
                            "fb_no_such_data", "fb_unavailable", "glossary"})


def build_graph(checkpointer):
    """15 nodes, 3 routers (build_card and fb_unavailable are the 14th/15th)."""
    g = StateGraph(ChatState)
    for name, fn in [("extract_intent", extract_intent), ("resolve_context", resolve_context),
                     ("call_tool", call_tool), ("build_card", build_card), ("synthesize", synthesize),
                     ("fallback_gate", fallback_gate),
                     ("fb_out_of_domain", fb_out_of_domain), ("fb_ambiguous", fb_ambiguous),
                     ("fb_missing", fb_missing), ("fb_no_data", fb_no_data), ("fb_rejected", fb_rejected),
                     ("fb_defer", fb_defer), ("fb_no_such_data", fb_no_such_data), ("fb_unavailable", fb_unavailable),
                     ("glossary", glossary)]:
        g.add_node(name, fn)
    g.add_edge(START, "extract_intent")
    g.add_conditional_edges("extract_intent", route_after_intent,
                            ["fallback_gate", "resolve_context", "glossary", "fb_no_such_data"])
    g.add_edge("resolve_context", "call_tool")
    g.add_conditional_edges("call_tool", route_after_tool, ["build_card", "fallback_gate", "fb_unavailable"])
    g.add_edge("build_card", "synthesize")
    g.add_conditional_edges("fallback_gate", route_fallback,
                            ["fb_defer", "fb_out_of_domain", "fb_ambiguous", "fb_missing", "fb_no_data", "fb_rejected"])
    for n in ("synthesize", "fb_out_of_domain", "fb_ambiguous", "fb_missing", "fb_no_data", "fb_rejected", "fb_defer",
              "fb_no_such_data", "fb_unavailable", "glossary"):
        g.add_edge(n, END)
    return g.compile(checkpointer=checkpointer)


async def startup() -> None:
    """Open the state backend + Governed API client, then compile the graph. Call once (FastAPI lifespan)."""
    global GRAPH
    saver = await chat_db.open_checkpointer()
    await governed_client.open_client()
    GRAPH = build_graph(saver)
    logger.info(f"[LangGraph] graph ready (state_backend={chat_db.backend()}, governed_mode={config.GOVERNED_MODE})")


async def shutdown() -> None:
    global GRAPH
    GRAPH = None
    await governed_client.close_client()
    await chat_db.close()


# ------------------------------------------------------------------------------ turn execution
def _is_state_error(e: BaseException) -> bool:
    """psycopg / psycopg_pool errors = the checkpoint store is unavailable."""
    return any(c.__module__.startswith("psycopg") for c in type(e).__mro__)


async def turn_events(thread_id: str, text: str, role: str = "manager", user_id: str = "poc-user",
                      request_id: str | None = None, fault: str | None = None, gov_fault: str | None = None):
    """Async generator of `(event_name, payload)` for one turn.

    Public events: status, card, token, fallback, error, done (see events.py). Internal: `_final` (full reply for the
    JSON endpoint). Cancelling the consumer cancels the graph run (CancelledError propagates; nothing keeps running).
    """
    if GRAPH is None:
        raise RuntimeError("graph not started: call `await graph.startup()` first")
    request_id = request_id or uuid.uuid4().hex
    budget = TurnBudget(config.LLM_CALL_BUDGET)
    run_cfg = {"configurable": {"thread_id": thread_id, "budget": budget, "request_id": request_id, "user_id": user_id,
                                "fault": fault if config.POC_ENABLE_FAULTS else None,
                                "gov_fault": gov_fault if config.POC_ENABLE_FAULTS else None},
               "recursion_limit": config.GRAPH_RECURSION_LIMIT}
    logger.info(f"[LangGraph] ──► turn started (thread_id='{thread_id}', role='{role}', request_id='{request_id}'): \"{text}\"")
    chat_db.warn_if_memory()
    vals: dict = {}
    failure: BaseException | None = None
    try:
        yield "status", {"stage": "understanding"}
        async for mode, chunk in GRAPH.astream({"user_text": text, "role": role}, run_cfg,
                                               stream_mode=["custom", "updates"]):
            if mode == "custom":
                payload = dict(chunk)
                yield payload.pop("event"), payload
            elif mode == "updates":
                for node, upd in chunk.items():
                    if node in FALLBACK_NODES and upd and upd.get("reply"):
                        yield "fallback", fallback_payload(upd["reply"])
        snap = await GRAPH.aget_state({"configurable": {"thread_id": thread_id}})
        vals = dict(snap.values or {})
    except asyncio.CancelledError:
        logger.info(f"[LangGraph] ◄── turn CANCELLED (client gone) thread_id='{thread_id}' request_id='{request_id}' "
                    f"llm_calls={budget.used} log={budget.log}")
        raise
    except Exception as e:
        failure = e

    if failure is not None:
        if _is_state_error(failure):
            logger.error(f"[LangGraph] state store unavailable: {failure!r}")
            code, msg = "STATE_UNAVAILABLE", "ระบบจัดเก็บบทสนทนาไม่พร้อมใช้งานชั่วคราว ลองใหม่อีกครั้งครับ"
        else:
            logger.exception(f"[LangGraph] turn failed: {failure!r}")
            code, msg = "INTERNAL_ERROR", "ระบบขัดข้อง ลองใหม่อีกครั้งครับ"
        yield "error", {"code": code, "text": msg}
        yield "done", {"trace_id": request_id, "llm_calls": budget.used, "fail_count": None, "degraded": False}
        return

    reply = dict(vals.get("reply") or {})
    reply["trace"] = vals.get("trace", [])
    reply["fail_count"] = vals.get("fail_count", 0)
    reply["llm_calls"] = budget.used
    reply["llm_call_log"] = list(budget.log)
    reply["trace_id"] = request_id
    fb_id = (reply.get("fallback") or {}).get("id")
    logger.info(f"[LangGraph] ◄── turn finished (status='{vals.get('status')}', fail_count={reply['fail_count']}, "
                f"comp='{(reply.get('component') or {}).get('type')}', fallback={fb_id}, llm_calls={budget.used} {budget.log})")
    yield "_final", reply
    yield "done", {"trace_id": request_id, "llm_calls": budget.used, "fail_count": reply["fail_count"],
                   "degraded": bool(reply.get("degraded"))}


class TurnFailed(Exception):
    def __init__(self, code: str, text: str):
        self.code, self.text = code, text
        super().__init__(f"{code}: {text}")


async def chat_json(thread_id: str, text: str, role: str = "manager", user_id: str = "poc-user",
                    request_id: str | None = None, fault: str | None = None, gov_fault: str | None = None) -> dict:
    """One-shot reply (POST /api/chat): drains the same stream and returns the assembled reply."""
    reply, error = None, None
    async for name, data in turn_events(thread_id, text, role, user_id, request_id, fault, gov_fault):
        if name == "_final":
            reply = data
        elif name == "error":
            error = data
    if reply is None:
        raise TurnFailed((error or {}).get("code", "INTERNAL_ERROR"), (error or {}).get("text", "turn failed"))
    return reply


async def reset(thread_id: str) -> None:
    try:
        await chat_db.delete_thread(thread_id)
    except Exception as e:
        logger.warning(f"[LangGraph] reset failed for thread '{thread_id}': {e!r}")
