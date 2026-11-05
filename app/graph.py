"""LangGraph conversation flow.

  START -> extract_intent -+-> (no tool)   -> fallback_gate
                           +-> (ambiguous) -> fallback_gate
                           +-> resolve_context -> call_tool -+-> ok -> synthesize -> END
                                                             +-> missing/invalid/forbidden/empty -> fallback_gate
  fallback_gate -> fb_defer | fb_out_of_domain | fb_ambiguous | fb_missing | fb_no_data | fb_rejected -> END
  extract_intent -> glossary (static text about the data / risk score / levels)      -> END   (no Governed API)
  extract_intent -> fb_no_such_data (FB-06: topic the dataset does not have)          -> END   (not counted in FB-05)

State is kept per thread by a MemorySaver checkpointer (fail_count + last_ranking give the bot memory).
"""
from __future__ import annotations

from typing import Any, TypedDict
import logging
import sys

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

from langgraph.graph import END, START, StateGraph

from . import chat_db, config, governed_api
from .governed_api import FIELD_HELP, TOOLS, Forbidden, InvalidParam, MissingParams
from .llm import get_llm
from . import knowledge
from .scenarios import FALLBACKS, GUARDS, USE_CASES, examples, sample_context

logger = logging.getLogger("app.graph")
llm = get_llm()


class ChatState(TypedDict, total=False):
    # input
    user_text: str
    role: str
    # per-turn working fields
    intent: dict
    tool_call: dict
    result: dict
    status: str            # ok | ood | ambiguous | missing | invalid | forbidden | empty
    detail: dict
    reply: dict
    trace: list
    unresolved_rank: int | None
    # memory across turns
    fail_count: int
    last_ranking: list
    last_time: str


def _t(state: ChatState, node: str, detail: Any) -> list:
    return [*state.get("trace", []), {"node": node, "detail": detail}]


# ------------------------------------------------------------------------------ nodes
def extract_intent(state: ChatState) -> dict:
    intent = llm.extract_intent(state["user_text"], {"last_ranking": state.get("last_ranking")})
    tc = {"tool_name": intent["tool_name"], "parameters": intent.get("parameters", {})}
    status = {None: "ood", "ambiguous": "ambiguous", "glossary": "glossary", "no_such_data": "nosuch"}.get(intent["tool_name"])
    logger.info(f"[LangGraph] extract_intent -> tool='{intent['tool_name']}', params={tc['parameters']}, confidence={intent.get('confidence')}")
    out = {"intent": intent, "tool_call": tc, "reply": None, "result": None, "detail": {}, "unresolved_rank": None,
           "trace": [{"node": "LangGraph · extract_intent", "detail": {"llm": llm.name, "tool_call": tc,
                                                                    "confidence": intent.get("confidence")}}]}
    if status:
        out["status"] = status
    else:
        out["status"] = "pending"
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


def call_tool(state: ChatState) -> dict:
    tc = state["tool_call"]
    logger.info(f"[LangGraph] call_tool -> invoking Governed API '{tc['tool_name']}' (role={state.get('role', 'manager')})")
    try:
        res = governed_api.execute(tc["tool_name"], tc["parameters"], role=state.get("role", "manager"))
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
    payload = {"tool": res.tool, "params": res.params, "period": res.period, "empty": res.empty,
               "data": res.data, "plate_known": res.plate_known}
    trace = _t(state, "Governed API", {"pipeline": res.pipeline, "normalized_params": res.params,
                                       "period": res.period, "empty": res.empty})
    status = "empty" if res.empty else "ok"
    logger.info(f"[LangGraph] call_tool -> Governed API returned status='{status}' (empty={res.empty})")
    return {"status": status, "result": payload, "trace": trace}


def route_after_tool(state: ChatState) -> str:
    dest = "synthesize" if state["status"] == "ok" else "fallback_gate"
    logger.info(f"[LangGraph] route_after_tool -> '{dest}' (status='{state['status']}')")
    return dest


def synthesize(state: ChatState) -> dict:
    r = state["result"]
    text = llm.synthesize(r["tool"], r["params"], r["period"], r["data"])
    uc = next((k for k, v in USE_CASES.items() if v["tool"] == r["tool"]), None)
    comp = {"type": {"risk_score": "stat_tile", "warning_history": "alert_list", "event_log": "event_log",
                     "driver_ranking": "ranking", "trip_timeline": "timeline"}[r["tool"]],
            "params": r["params"], "period": r["period"], **r["data"]}
    logger.info(f"[LangGraph] synthesize -> generated component='{comp['type']}', use_case='{uc}'")
    memory: dict = {"fail_count": 0}
    if r["tool"] == "driver_ranking":
        memory["last_ranking"] = [{"rank": x["rank"], "driver_name": x["driver_name"],
                                   "license_plate": x["license_plate"]} for x in r["data"]["ranking"]]
        memory["last_time"] = state["tool_call"]["parameters"].get("relative_time")
    follow = []
    if r["tool"] == "driver_ranking":
        follow = [{"label": "อันดับ 1 มีปัญหาอะไรบ้าง", "text": "อันดับ 1 มีปัญหาอะไรบ้าง"}]
    reply = {"text": text, "component": comp, "chips": follow, "fallback": None,
             "use_case": {"id": uc, **USE_CASES[uc]} if uc else None}
    return {"reply": reply, **memory, "trace": _t(state, "LangGraph · synthesize", f"{llm.name} → text + UI component '{comp['type']}'")}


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
def build_graph():
    g = StateGraph(ChatState)
    for name, fn in [("extract_intent", extract_intent), ("resolve_context", resolve_context),
                     ("call_tool", call_tool), ("synthesize", synthesize), ("fallback_gate", fallback_gate),
                     ("fb_out_of_domain", fb_out_of_domain), ("fb_ambiguous", fb_ambiguous),
                     ("fb_missing", fb_missing), ("fb_no_data", fb_no_data), ("fb_rejected", fb_rejected),
                     ("fb_defer", fb_defer), ("fb_no_such_data", fb_no_such_data), ("glossary", glossary)]:
        g.add_node(name, fn)
    g.add_edge(START, "extract_intent")
    g.add_conditional_edges("extract_intent", route_after_intent,
                            ["fallback_gate", "resolve_context", "glossary", "fb_no_such_data"])
    g.add_edge("resolve_context", "call_tool")
    g.add_conditional_edges("call_tool", route_after_tool, ["synthesize", "fallback_gate"])
    g.add_conditional_edges("fallback_gate", route_fallback,
                            ["fb_defer", "fb_out_of_domain", "fb_ambiguous", "fb_missing", "fb_no_data", "fb_rejected"])
    for n in ("synthesize", "fb_out_of_domain", "fb_ambiguous", "fb_missing", "fb_no_data", "fb_rejected", "fb_defer",
              "fb_no_such_data", "glossary"):
        g.add_edge(n, END)
    checkpointer = chat_db.get_checkpointer()
    return g.compile(checkpointer=checkpointer)


GRAPH = build_graph()


def chat(thread_id: str, text: str, role: str = "manager") -> dict:
    logger.info(f"[LangGraph] ──► Chat turn started (thread_id='{thread_id}', role='{role}'): \"{text}\"")
    out = GRAPH.invoke({"user_text": text, "role": role}, config={"configurable": {"thread_id": thread_id}})
    reply = out["reply"]
    reply["trace"] = out["trace"]
    reply["fail_count"] = out.get("fail_count", 0)
    fb_id = (reply.get("fallback") or {}).get("id")
    comp_type = (reply.get("component") or {}).get("type")
    logger.info(f"[LangGraph] ◄── Chat turn finished (status='{out.get('status')}', fail_count={reply['fail_count']}, comp='{comp_type}', fallback={fb_id})")
    return reply


def reset(thread_id: str) -> None:
    try:
        chat_db.delete_thread(thread_id)
    except Exception:
        pass
