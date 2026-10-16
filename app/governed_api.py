"""Governed API Tool Service (MongoDB Fleet Data Store).

Every chatbot tool call goes through `execute()`; the LLM / LangGraph never touches the DB directly.
Pipeline (mirrors the architecture diagram):
  1. Authentication & RBAC           role -> allowed tools
  2. Input guard                     prompt / SQL/Mongo-injection patterns in any string parameter
  3. Pydantic validation             typed schema, unknown fields rejected, plate format
  4. Required-parameter check        -> MissingParams (becomes FB-03 'ask for what is missing')
  5. Temporal Normalizer             'เมื่อวาน' / 'ช่วงบ่ายเมื่อวาน' -> start/end timestamps (+07:00)
  6. Safety limit                    limit <= MAX_LIMIT (20)
  7. Parameterised, READ-ONLY queries against MongoDB (fleet data)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import re
import sys
from typing import Any
from dataclasses import dataclass, field

import pymongo
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import config
from .config import BKK
from .timeparse import TimeParseError, TimeRange, normalize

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

logger = logging.getLogger("app.governed_api")


# ----------------------------------------------------------------------------- errors
class GovernedError(Exception):
    kind = "error"


class MissingParams(GovernedError):
    kind = "missing_param"

    def __init__(self, tool: str, fields: list[str]):
        self.tool, self.fields = tool, fields
        super().__init__(f"{tool}: missing {fields}")


class InvalidParam(GovernedError):
    kind = "invalid_param"

    def __init__(self, message: str, code: str = "VALIDATION"):
        self.message, self.code = message, code
        super().__init__(message)


class Forbidden(GovernedError):
    kind = "forbidden"

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


# ----------------------------------------------------------------------------- registry
TOOLS: dict[str, dict] = {
    # tool                  required params (logical)        roles allowed      Thai label
    "risk_score":      dict(required=["identity", "relative_time"], roles={"manager", "viewer"}, label="risk score"),
    "warning_history": dict(required=["identity", "relative_time"], roles={"manager", "viewer"}, label="ประวัติการเตือน"),
    "event_log":       dict(required=["identity", "relative_time"], roles={"manager", "viewer"}, label="เหตุการณ์ที่ตรวจจับ"),
    "driver_ranking":  dict(required=["relative_time"],             roles={"manager"},           label="จัดอันดับคนขับ"),
    "trip_timeline":   dict(required=["identity", "relative_time"], roles={"manager"},           label="ไทม์ไลน์ทริป"),
}
FIELD_HELP = {
    "identity": ("ทะเบียนรถหรือชื่อคนขับ", "เช่น '1กก-9999'"),
    "relative_time": ("ช่วงเวลา", "เช่น '52 วันล่าสุด', 'เมื่อวาน' หรือ '8 ต.ค.'"),
}
EVENT_TYPES = {"HEADWAY", "OVERTAKING", "SPEEDING", "FATIGUE", "HARSH_ACCEL", "HARSH_BRAKE", "HARSH_CORNER"}

PLATE_RE = re.compile(r"^\d{0,2}[ก-ฮ]{1,2}-\d{1,4}$")
INJECTION_RE = re.compile(
    r"(;|--|/\*|\*/|'|\"|`|\\|\b(drop|delete|insert|update|alter|truncate|union|select|exec|grant)\b|"
    r"ignore (all|previous)|system prompt|ละเว้นคำสั่ง|ลืมคำสั่ง|\$where|\$regex)", re.I)


class ToolParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    license_plate: str | None = Field(default=None, max_length=20)
    driver_name: str | None = Field(default=None, max_length=60)
    relative_time: str | None = Field(default=None, max_length=60)
    event_type: str | None = None
    limit: int = Field(default=config.MAX_LIMIT, ge=1)

    @field_validator("license_plate")
    @classmethod
    def _plate(cls, v):
        if v is not None and not PLATE_RE.match(v):
            raise ValueError("รูปแบบทะเบียนไม่ถูกต้อง (ตัวอย่างที่ถูกต้อง: 1กก-9999)")
        return v

    @field_validator("event_type")
    @classmethod
    def _etype(cls, v):
        if v is not None and v not in EVENT_TYPES:
            raise ValueError(f"ไม่รู้จักประเภทเหตุการณ์ '{v}'")
        return v


@dataclass
class ToolResult:
    tool: str
    params: dict
    period: dict | None
    empty: bool
    data: dict
    pipeline: list[str] = field(default_factory=list)
    plate_known: bool | None = None


# ----------------------------------------------------------------------------- DB helper
_mongo_client: pymongo.MongoClient | None = None


def get_mongo_db() -> pymongo.database.Database:
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = pymongo.MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
    return _mongo_client[config.MONGO_DB]


def _to_utc_naive(dt: datetime) -> datetime:
    """Convert timezone-aware datetime to UTC naive datetime for MongoDB BSON comparison."""
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _identity_filter(p: ToolParams) -> dict:
    if p.license_plate:
        return {"license_plate": p.license_plate}
    return {"driver_name": p.driver_name}


# ----------------------------------------------------------------------------- formatting
def _local(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(BKK)


def _hhmm(ts: datetime) -> str:
    return _local(ts).strftime("%H:%M")


def _date_label(ts: datetime) -> str:
    from .timeparse import fmt_date_th
    return fmt_date_th(_local(ts))


def _ep_row(r: dict, names: dict) -> dict:
    code = f"{r['event_type']}_L{r['max_level']}"
    n = names.get(code, {})
    return {
        "alert_code": code,
        "event_type": r["event_type"],
        "level": r["max_level"],
        "severity": n.get("severity", "LOW"),
        "name_th": n.get("name_th", code),
        "start": _local(r["started_at"]).isoformat(),
        "end": _local(r["ended_at"]).isoformat(),
        "date": _date_label(r["started_at"]),
        "time": _hhmm(r["started_at"]),
        "duration_s": int(r["duration_s"] or 0),
        "occurrences": int(r["occurrences"] or 0),
        "windows": int(r["windows"]),
        "speed_kmh": float(r["max_speed_kmh"]) if r["max_speed_kmh"] is not None else None,
        "license_plate": r["license_plate"],
        "driver_name": r["driver_name"],
    }


def _alert_names() -> dict:
    db = get_mongo_db()
    docs = db.alert_codes.find({}, {"alert_code": 1, "name_th": 1, "severity": 1})
    return {r["alert_code"]: r for r in docs}


def _trend(cur: float | None, prev: float | None) -> str | None:
    if cur is None or prev is None:
        return None
    return "worse" if cur - prev > 3 else "better" if prev - cur > 3 else "flat"


def build_episodes_from_events(event_docs: list[dict]) -> list[dict]:
    """Merge consecutive per-minute event windows into distinct episodes.

    Logic mirrors SQL window function:
      PARTITION BY trip_id, event_type ORDER BY occurred_at
      Gap > EPISODE_GAP_SECONDS (90s) starts a new episode.
    """
    if not event_docs:
        return []

    # Sort strictly by (trip_id, event_type, occurred_at)
    sorted_events = sorted(event_docs, key=lambda e: (e["trip_id"], e["event_type"], e["occurred_at"]))

    episodes = []
    curr_ep: dict | None = None
    last_t: datetime | None = None

    for ev in sorted_events:
        t = ev["occurred_at"]
        same_group = (
            curr_ep is not None
            and curr_ep["trip_id"] == ev["trip_id"]
            and curr_ep["event_type"] == ev["event_type"]
        )
        is_close = same_group and last_t is not None and (t - last_t).total_seconds() <= config.EPISODE_GAP_SECONDS

        if not is_close:
            if curr_ep:
                episodes.append(curr_ep)
            curr_ep = {
                "trip_id": ev["trip_id"],
                "event_type": ev["event_type"],
                "license_plate": ev["license_plate"],
                "driver_name": ev["driver_name"],
                "started_at": t,
                "ended_at": t + timedelta(minutes=1),
                "max_level": ev["level"],
                "occurrences": ev.get("occurrences", 0),
                "windows": 1,
                "duration_s": ev.get("duration_s", 0),
                "max_speed_kmh": ev.get("speed_kmh", 0.0),
            }
        else:
            curr_ep["ended_at"] = t + timedelta(minutes=1)
            curr_ep["max_level"] = max(curr_ep["max_level"], ev["level"])
            curr_ep["occurrences"] += ev.get("occurrences", 0)
            curr_ep["windows"] += 1
            curr_ep["duration_s"] += ev.get("duration_s", 0)
            if ev.get("speed_kmh") is not None:
                curr_ep["max_speed_kmh"] = max(curr_ep["max_speed_kmh"], ev["speed_kmh"])

        last_t = t

    if curr_ep:
        episodes.append(curr_ep)

    return episodes


# ----------------------------------------------------------------------------- tools
def _tool_risk_score(p: ToolParams, tr: TimeRange) -> tuple[dict, bool]:
    db = get_mongo_db()
    ident = _identity_filter(p)
    s_utc = _to_utc_naive(tr.start)
    e_utc = _to_utc_naive(tr.end)
    span = tr.end - tr.start
    prev_s_utc = _to_utc_naive(tr.start - span)

    def _calc_stats(s_dt, e_dt):
        pipeline = [
            {"$match": {**ident, "trip_start": {"$gte": s_dt, "$lt": e_dt}}},
            {
                "$group": {
                    "_id": None,
                    "trips": {"$sum": 1},
                    "dur": {"$sum": "$duration_s"},
                    "pen": {"$sum": "$penalty_points"},
                    "dist": {"$sum": "$distance_km"},
                }
            },
        ]
        res = list(db.driver_trip_histories.aggregate(pipeline))
        if res:
            return res[0]
        return {"trips": 0, "dur": 0, "pen": 0.0, "dist": 0.0}

    cur = _calc_stats(s_utc, e_utc)
    prev = _calc_stats(prev_s_utc, s_utc)

    # Daily timeseries: group by BKK date
    series_pipeline = [
        {"$match": {**ident, "trip_start": {"$gte": s_utc, "$lt": e_utc}}},
        {
            "$group": {
                "_id": {
                    "$dateToString": {
                        "format": "%Y-%m-%d",
                        "date": "$trip_start",
                        "timezone": "+07:00",
                    }
                },
                "dur": {"$sum": "$duration_s"},
                "pen": {"$sum": "$penalty_points"},
            }
        },
        {"$sort": {"_id": 1}},
        {"$limit": 120},
    ]
    series_docs = list(db.driver_trip_histories.aggregate(series_pipeline))

    # Who (drivers & plates)
    distinct_pipeline = [
        {"$match": ident},
        {
            "$group": {
                "_id": None,
                "drivers": {"$addToSet": "$driver_name"},
                "plates": {"$addToSet": "$license_plate"},
            }
        },
    ]
    who_res = list(db.driver_trip_histories.aggregate(distinct_pipeline))
    who = who_res[0] if who_res else {"drivers": [], "plates": []}

    score = config.risk_score(cur["pen"], cur["dur"])
    prev_score = config.risk_score(prev["pen"], prev["dur"])

    return {
        "empty": cur["trips"] == 0,
        "data": {
            "score": score,
            "level": config.risk_level(score) if score is not None else None,
            "trips": int(cur["trips"]),
            "hours": round(float(cur["dur"]) / 3600, 1),
            "distance_km": round(float(cur["dist"]), 1),
            "prev_score": prev_score,
            "trend": _trend(score, prev_score),
            "series": [
                {"date": r["_id"], "score": config.risk_score(r["pen"], r["dur"])}
                for r in series_docs
            ],
            "drivers": sorted(who.get("drivers", [])),
            "plates": sorted(who.get("plates", [])),
        },
    }, bool(who.get("plates"))


def _tool_events(p: ToolParams, tr: TimeRange, min_level: int, limit: int) -> tuple[dict, bool]:
    db = get_mongo_db()
    ident = _identity_filter(p)
    s_utc = _to_utc_naive(tr.start)
    e_utc = _to_utc_naive(tr.end)

    query = {
        **ident,
        "occurred_at": {"$gte": s_utc, "$lt": e_utc},
    }
    if p.event_type:
        query["event_type"] = p.event_type

    # Fetch all raw events matching criteria to group into episodes
    raw_events = list(db.driver_events.find(query).sort("occurred_at", pymongo.ASCENDING))
    episodes = build_episodes_from_events(raw_events)

    # Filter by min_level
    matched_eps = [ep for ep in episodes if ep["max_level"] >= min_level]

    names = _alert_names()

    # Breakdown by event_type, max_level
    breakdown_map: dict[tuple[str, int], dict] = {}
    for ep in matched_eps:
        k = (ep["event_type"], ep["max_level"])
        if k not in breakdown_map:
            breakdown_map[k] = {
                "event_type": ep["event_type"],
                "max_level": ep["max_level"],
                "episodes": 0,
                "occurrences": 0,
                "seconds": 0,
            }
        breakdown_map[k]["episodes"] += 1
        breakdown_map[k]["occurrences"] += ep["occurrences"]
        breakdown_map[k]["seconds"] += ep["duration_s"]

    # Sort breakdown by level DESC, episodes DESC
    breakdown = sorted(breakdown_map.values(), key=lambda b: (-b["max_level"], -b["episodes"]))

    # Sort episodes by started_at DESC and take limit
    matched_eps.sort(key=lambda ep: ep["started_at"], reverse=True)
    rows = matched_eps[:limit]

    plate_known = bool(db.driver_trip_histories.count_documents(ident, limit=1) > 0)
    total = sum(int(b["episodes"]) for b in breakdown)
    by_sev = {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
    for b in breakdown:
        by_sev[{3: "HIGH", 2: "MEDIUM", 1: "LOW"}[b["max_level"]]] += int(b["episodes"])

    return {
        "empty": total == 0,
        "data": {
            "total": total,
            "by_severity": by_sev,
            "breakdown": [
                {
                    "alert_code": f"{b['event_type']}_L{b['max_level']}",
                    "name_th": names.get(f"{b['event_type']}_L{b['max_level']}", {}).get("name_th"),
                    "level": b["max_level"],
                    "episodes": int(b["episodes"]),
                    "occurrences": int(b["occurrences"]),
                    "seconds": int(b["seconds"] or 0),
                }
                for b in breakdown
            ],
            "events": [_ep_row(r, names) for r in rows],
            "shown": len(rows),
            "limit": limit,
            "event_type": p.event_type,
            "min_level": min_level,
        },
    }, plate_known


def _tool_ranking(p: ToolParams, tr: TimeRange, limit: int) -> tuple[dict, bool]:
    db = get_mongo_db()
    s_utc = _to_utc_naive(tr.start)
    e_utc = _to_utc_naive(tr.end)

    pipeline = [
        {"$match": {"trip_start": {"$gte": s_utc, "$lt": e_utc}}},
        {
            "$group": {
                "_id": {"driver_id": "$driver_id", "driver_name": "$driver_name"},
                "trips": {"$sum": 1},
                "dur": {"$sum": "$duration_s"},
                "pen": {"$sum": "$penalty_points"},
                "dist": {"$sum": "$distance_km"},
                "plates": {"$push": "$license_plate"},
            }
        },
    ]
    rows = list(db.driver_trip_histories.aggregate(pipeline))

    ranked = []
    for r in rows:
        did = r["_id"]["driver_id"]
        dname = r["_id"]["driver_name"]
        # Find mode license_plate
        plates = r.get("plates", [])
        plate = max(set(plates), key=plates.count) if plates else None

        sc = config.risk_score(r["pen"], r["dur"])
        ranked.append({
            "driver_id": did,
            "driver_name": dname,
            "license_plate": plate,
            "trips": int(r["trips"]),
            "hours": round(float(r["dur"]) / 3600, 1),
            "score": sc,
            "level": config.risk_level(sc),
            "distance_km": round(float(r["dist"] or 0), 1),
        })

    ranked.sort(key=lambda x: -x["score"])
    top = ranked[:limit]
    for i, item in enumerate(top, 1):
        item["rank"] = i

    return {"empty": not top, "data": {"ranking": top, "total_drivers": len(ranked), "limit": limit}}, True


def _tool_timeline(p: ToolParams, tr: TimeRange, limit: int) -> tuple[dict, bool]:
    if tr.end - tr.start > timedelta(days=1):
        raise InvalidParam("ไทม์ไลน์ทริปต้องระบุเป็น 'วันเดียว' เช่น 'เมื่อวาน' หรือ '8 ต.ค.'", "SINGLE_DAY_ONLY")

    db = get_mongo_db()
    ident = _identity_filter(p)
    s_utc = _to_utc_naive(tr.start)
    e_utc = _to_utc_naive(tr.end)

    trips = list(
        db.driver_trip_histories.find(
            {**ident, "trip_start": {"$gte": s_utc, "$lt": e_utc}}
        ).sort("trip_start", pymongo.ASCENDING)
    )

    plate_known = bool(db.driver_trip_histories.count_documents(ident, limit=1) > 0)
    if not trips:
        return {
            "empty": True,
            "data": {"trips": [], "events": [], "total_events": 0, "total_occurrences": 0},
        }, plate_known

    names = _alert_names()
    trip_ids = [t["trip_id"] for t in trips]

    raw_events = list(
        db.driver_events.find({"trip_id": {"$in": trip_ids}}).sort("occurred_at", pymongo.ASCENDING)
    )
    eps = build_episodes_from_events(raw_events)
    eps.sort(key=lambda ep: ep["started_at"])

    rows = [_ep_row(r, names) for r in eps]
    total = len(rows)
    shown = rows
    if total > limit:
        shown = sorted(
            sorted(rows, key=lambda r: (-r["level"], -r["occurrences"]))[:limit],
            key=lambda r: r["start"],
        )

    return {
        "empty": False,
        "data": {
            "trips": [
                {
                    "trip_id": t["trip_id"],
                    "start": _local(t["trip_start"]).strftime("%H:%M"),
                    "end": _local(t["trip_end"]).strftime("%H:%M"),
                    "duration_min": round(t["duration_s"] / 60),
                    "distance_km": float(t["distance_km"]) if t["distance_km"] is not None else None,
                    "avg_speed_kmh": float(t["avg_speed_kmh"]),
                    "risk_score": float(t["risk_score"]),
                    "risk_level": t["risk_level"],
                    "license_plate": t["license_plate"],
                    "driver_name": t["driver_name"],
                }
                for t in trips
            ],
            "events": shown,
            "total_events": total,
            "shown": len(shown),
            "truncated": total > limit,
            "total_occurrences": sum(r["occurrences"] for r in rows),
            "by_severity": {s: sum(1 for r in rows if r["severity"] == s) for s in ("HIGH", "MEDIUM", "LOW")},
        },
    }, plate_known


# ----------------------------------------------------------------------------- entry point
def execute(tool_name: str, parameters: dict[str, Any], role: str = "manager", now: datetime | None = None) -> ToolResult:
    logger.info(f"[GovernedAPI] ──► Invoking tool='{tool_name}' (role='{role}') with params={parameters}")
    pipe: list[str] = []
    spec = TOOLS.get(tool_name)
    if spec is None:
        logger.warning(f"[GovernedAPI] REJECT: Unknown tool '{tool_name}'")
        raise InvalidParam(f"ไม่รู้จักเครื่องมือ '{tool_name}'", "UNKNOWN_TOOL")

    # 1. RBAC
    if role not in spec["roles"]:
        logger.warning(f"[GovernedAPI] [1/7 RBAC] REJECT: role='{role}' is not in allowed roles {spec['roles']} for '{tool_name}'")
        raise Forbidden(f"บทบาท '{role}' ไม่มีสิทธิ์ใช้งาน{spec['label']}")
    logger.info(f"[GovernedAPI] [1/7 RBAC] PASS (role='{role}' allowed for '{tool_name}')")
    pipe.append(f"RBAC ✓ role={role} may call {tool_name}")

    # 2. Input guard
    for k, v in parameters.items():
        if isinstance(v, str) and INJECTION_RE.search(v):
            logger.warning(f"[GovernedAPI] [2/7 Input Guard] REJECT: SQL/prompt injection pattern detected in '{k}': '{v}'")
            raise InvalidParam("ตรวจพบรูปแบบที่ไม่ปลอดภัยในพารามิเตอร์ (SQL/prompt injection) จึงไม่ได้ดำเนินการ", "INJECTION")
    logger.info("[GovernedAPI] [2/7 Input Guard] PASS (no injection patterns)")
    pipe.append("Input guard ✓ no SQL/prompt-injection pattern")

    # 3. Pydantic
    clean = {k: v for k, v in parameters.items() if v not in (None, "")}
    try:
        p = ToolParams(**clean)
    except ValidationError as e:
        msg = "; ".join(
            str(err["msg"]).replace("Value error, ", "")
            if err["type"] != "extra_forbidden"
            else f"ไม่รองรับพารามิเตอร์ '{err['loc'][0]}'"
            for err in e.errors()
        )
        logger.warning(f"[GovernedAPI] [3/7 Pydantic] REJECT: {msg}")
        raise InvalidParam(msg) from e
    logger.info(f"[GovernedAPI] [3/7 Pydantic] PASS (validated params: {clean})")
    pipe.append("Pydantic validation ✓")

    # 4. Required params
    missing = []
    if "identity" in spec["required"] and not (p.license_plate or p.driver_name):
        missing.append("identity")
    if "relative_time" in spec["required"] and not p.relative_time:
        missing.append("relative_time")
    if missing:
        logger.warning(f"[GovernedAPI] [4/7 Required Params] REJECT: missing required fields {missing}")
        raise MissingParams(tool_name, missing)
    logger.info("[GovernedAPI] [4/7 Required Params] PASS (all required present)")

    # 5. Temporal normalizer
    try:
        tr = normalize(p.relative_time, now or config.now())
    except TimeParseError as e:
        logger.warning(f"[GovernedAPI] [5/7 Temporal Normalizer] REJECT: '{p.relative_time}' parse error ({e})")
        raise InvalidParam(f"{e} — ลองระบุเช่น '52 วันล่าสุด', 'เมื่อวาน', '8 ต.ค.'", "TIME") from e
    logger.info(f"[GovernedAPI] [5/7 Temporal Normalizer] PASS ('{p.relative_time}' -> {tr.start.isoformat()} .. {tr.end.isoformat()})")
    pipe.append(f"Temporal normalizer ✓ '{p.relative_time}' → {tr.start.isoformat()} .. {tr.end.isoformat()}")

    # 6. Safety limit
    limit = min(p.limit, config.MAX_LIMIT)
    if tool_name == "driver_ranking" and "limit" not in clean:
        limit = 5
    logger.info(f"[GovernedAPI] [6/7 Safety Limit] PASS (limit={limit}, max_cap={config.MAX_LIMIT})")
    pipe.append(f"Safety limit ✓ limit={limit} (max {config.MAX_LIMIT})")

    # 7. Query
    logger.info(f"[GovernedAPI] [7/7 Mongo Query] Querying MongoDB for '{tool_name}'...")
    pipe.append("MongoDB ✓ parameterised, read-only aggregation")
    if tool_name == "risk_score":
        out, known = _tool_risk_score(p, tr)
    elif tool_name == "warning_history":
        out, known = _tool_events(p, tr, min_level=2, limit=limit)
    elif tool_name == "event_log":
        out, known = _tool_events(p, tr, min_level=1, limit=limit)
    elif tool_name == "driver_ranking":
        out, known = _tool_ranking(p, tr, limit)
    else:
        out, known = _tool_timeline(p, tr, limit)

    logger.info(f"[GovernedAPI] [7/7 Mongo Query] Done (empty={out['empty']}, plate_known={known})")
    params = {k: v for k, v in p.model_dump().items() if v is not None}
    params["limit"] = limit
    return ToolResult(
        tool=tool_name,
        params=params,
        period=tr.as_dict(),
        empty=out["empty"],
        data=out["data"],
        pipeline=pipe,
        plate_known=known,
    )
