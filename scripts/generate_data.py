"""
generate_data.py
================
Builds the POC dataset from the i-Dreams sample CSV.

Outputs (in --out, default ../data/generated):
  1. i-Dream-Sample_dataset.shifted.csv  same columns/rows as the sample, only the trip
                                         timestamps are re-based (so data lands in "this month")
  2. mapping_vehicles.csv                vehicle_uuid -> fake Thai license plate
  3. mapping_drivers.csv                 driver_uuid  -> driver_id + fake Thai driver name
  4. driver_trip_histories.csv           1 row / trip  (+ risk score)
  5. driver_events.csv                   1 row / detected event (per minute window)
  6. alert_codes.csv                     alert code dictionary

Usage:
  python scripts/generate_data.py                       # anchor = today (Asia/Bangkok)
  python scripts/generate_data.py --anchor-date 2026-10-12 --window-days 30
  python scripts/generate_data.py --mode shift          # plain whole-week shift
  python scripts/generate_data.py --source path/to/sample.csv --seed 7

Time re-basing (the sample spans ~8 months but only 52 active days, so a plain shift would leave
most of it outside "this month"). Two modes:
  --mode compress (default)  the 52 active days are order-preserving mapped into the window
                             [anchor - window_days + 1, anchor]  (default 52 days = 1 active day -> 1 calendar day, today included). Time-of-day is kept.
                             If one driver ends up with overlapping trips, the later trip is pushed
                             back-to-back (+10 min gap) so a driver is never in 2 trips at once.
  --mode shift               every trip moves by the SAME whole number of weeks (weekday preserved);
                             latest trip lands on/just before the anchor. Gaps are preserved.
Original start times are kept in the `source_trip_start` column.
"""
from __future__ import annotations

import argparse
import random
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT.parents[1] / "data-sample" / "i-Dreams" / "i-Dream-Sample_dataset.csv"
DEFAULT_OUT = ROOT / "data" / "generated"
BKK = ZoneInfo("Asia/Bangkok")

# --------------------------------------------------------------------------------------
# Risk score config (simple + transparent - change here, then re-run the script)
# --------------------------------------------------------------------------------------
LEVEL_WEIGHT = {1: 1.0, 2: 3.0, 3: 10.0}   # penalty points per SECOND at level 1/2/3 (harsh: L/M/H)
# i-DREAMS (D6.1/D6.3 Table 2) counts level 1 of Headway / Overtaking / Speeding as "Normal Driving":
# no penalty and no event (decisions D-22, D-23). Fatigue level 1 is "Dangerous" in i-DREAMS -> unchanged.
# Harsh events (DEM) keep their weights (D-24): i-DREAMS does not say which L/M/H is normal.
NORMAL_AT_LEVEL_1 = {"HEADWAY", "OVERTAKING", "SPEEDING"}
GPS_MAX_M_PER_MIN = 3000                     # > 3,000 m in one 60 s window (> 180 km/h) = GPS jump -> excluded from distance
RISK_SCALE = 14600.0                         # penalty points per driving HOUR that maps to score 100 (capped)
                                             # (= ~243 points / minute; calibrated after D-22/D-23/harsh fix so the median trip ~ 50)
RISK_BANDS = [(65, "HIGH"), (40, "MEDIUM"), (0, "LOW")]

# --------------------------------------------------------------------------------------
# Alert code dictionary
# --------------------------------------------------------------------------------------
IDREAMS_TYPES = {  # event_type: (source column prefix, Thai, English)
    "HEADWAY": ("iDreams_Headway_Map", "ขับตามชิด", "Tailgating (headway)"),
    "OVERTAKING": ("iDreams_Overtaking_Map", "แซงผิดกฎ", "Illegal overtaking"),
    "SPEEDING": ("iDreams_Speeding_Map", "ขับเร็วเกินกำหนด", "Speeding"),
    "FATIGUE": ("iDreams_Fatigue_Map", "ความเหนื่อยล้า", "Fatigue (driving-duration based)"),   # D-01: measured from driving time, not symptoms
}
HARSH_TYPES = {  # event_type: (column stem, Thai, English)
    "HARSH_ACCEL": ("ha", "เร่งกระชาก", "Harsh acceleration"),
    "HARSH_BRAKE": ("hb", "เบรกกะทันหัน", "Harsh braking"),
    "HARSH_CORNER": ("hc", "เข้าโค้งแรง", "Harsh cornering"),
}
LEVEL_SEVERITY = {1: "LOW", 2: "MEDIUM", 3: "HIGH"}
LEVEL_LABEL_TH = {1: "เตือน", 2: "อันตราย", 3: "วิกฤต"}
HARSH_LEVEL_COL = {1: "L", 2: "M", 3: "H"}


def level_weight(event_type: str, level: int) -> float:
    return 0.0 if (level == 1 and event_type in NORMAL_AT_LEVEL_1) else LEVEL_WEIGHT[level]


def alert_code(event_type: str, level: int) -> str:
    return f"{event_type}_L{level}"


def build_alert_codes() -> pd.DataFrame:
    rows = []
    for ti, (et, (_, th, en)) in enumerate({**IDREAMS_TYPES, **HARSH_TYPES}.items(), start=1):
        for lv in (1, 2, 3):
            rows.append(
                dict(alert_code=alert_code(et, lv), alert_no=f"A{ti:02d}{lv:02d}", event_type=et, level=lv,
                     severity=LEVEL_SEVERITY[lv], name_th=f"{th} ({LEVEL_LABEL_TH[lv]})",
                     name_en=f"{en} - level {lv}",
                     source="iDreams map" if et in IDREAMS_TYPES else "Driving events (DEM)")
            )
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
# Fake Thai identities (deterministic from seed + sorted uuid order)
# --------------------------------------------------------------------------------------
THAI_FIRST = ["สมชาย", "สมศักดิ์", "ประเสริฐ", "วิชัย", "สุรชัย", "อนุชา", "ธนากร", "กิตติพงษ์",
              "ชัยวัฒน์", "ปรีชา", "มานะ", "ณรงค์"]
THAI_LAST = ["ใจดี", "สุขสวัสดิ์", "แก้วมณี", "ทองคำ", "รุ่งเรือง", "พงษ์ไพร", "มั่นคง", "ศรีสุข",
             "บุญเรือง", "วงศ์ใหญ่", "เพชรรัตน์", "จันทร์เพ็ญ"]
PLATE_CONSONANTS = list("กขคงจฉชญดตนบปพมยรลวศสหอฮ")


def make_plate_mapping(vehicle_uuids: list[str], rng: random.Random) -> pd.DataFrame:
    used, rows = set(), []
    for i, vid in enumerate(sorted(vehicle_uuids), start=1):
        while True:
            plate = f"{rng.randint(1, 9)}{rng.choice(PLATE_CONSONANTS)}{rng.choice(PLATE_CONSONANTS)}-{rng.randint(1000, 9999)}"
            if plate not in used:
                used.add(plate)
                break
        rows.append(dict(vehicle_uuid=vid, vehicle_no=f"V{i:03d}", license_plate=plate))
    return pd.DataFrame(rows)


def make_driver_mapping(driver_uuids: list[str], rng: random.Random) -> pd.DataFrame:
    firsts, lasts = THAI_FIRST[:], THAI_LAST[:]
    rng.shuffle(firsts)
    rng.shuffle(lasts)
    rows = []
    for i, did in enumerate(sorted(driver_uuids), start=1):
        rows.append(dict(driver_uuid=did, driver_id=f"D{i:03d}",
                         driver_name=f"{firsts[i - 1]} {lasts[i - 1]}"))
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
def risk_band(score: float) -> str:
    for threshold, name in RISK_BANDS:
        if score >= threshold:
            return name
    return "LOW"


def load_sample(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, low_memory=False)
    df = df.loc[:, ~df.columns.str.startswith("Unnamed")]
    df = df.loc[:, ~df.columns.str.lower().isin(["check"])]  # separator columns, no data
    df["_orig_start"] = pd.to_datetime(
        df["trip_start_"] + " " + df["tirp_start_time"].str[:8], format="%d/%m/%Y %H:%M:%S"
    )  # the sample offset is +00:00 -> UTC
    df["_orig_end"] = pd.to_datetime(df["trip_end_"], utc=True).dt.tz_localize(None)
    return df


def compute_trip_shifts(df: pd.DataFrame, anchor: date, mode: str, window_days: int) -> pd.Series:
    """Return a per-row timedelta (constant inside a trip) that re-bases trips to the anchor."""
    trips = df.groupby("trip_uuid_").agg(start=("_orig_start", "first"), end=("_orig_end", "first"),
                                         driver=("driver_uuid_", "first"))
    if mode == "shift":
        weeks = (anchor - trips["end"].max().date()).days // 7
        shift = pd.Series(pd.Timedelta(days=7 * weeks), index=trips.index)
    else:
        days = sorted(trips["start"].dt.date.unique())
        n = len(days)
        win_start = anchor - timedelta(days=window_days - 1)
        new_day = {d: win_start + timedelta(days=round(i * (window_days - 1) / max(n - 1, 1))) for i, d in enumerate(days)}
        shift = trips["start"].dt.date.map(lambda d: pd.Timedelta(days=(new_day[d] - d).days))
        # a driver must not be in two trips at once -> push overlapping trips back-to-back
        gap = pd.Timedelta(minutes=10)
        for _, g in trips.assign(shift=shift).groupby("driver"):
            g = g.assign(ns=g["start"] + g["shift"], ne=g["end"] + g["shift"]).sort_values("ns")
            prev_end = None
            for tid, r in g.iterrows():
                ns, ne = r["ns"], r["ne"]
                if prev_end is not None and ns < prev_end + gap:
                    extra = prev_end + gap - ns
                    shift[tid] += extra
                    ne += extra
                prev_end = ne
    return df["trip_uuid_"].map(shift)


def build_shifted_csv(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    new_start = out["_orig_start"] + out["_shift"]
    new_end = out["_orig_end"] + out["_shift"]
    out["trip_start_"] = new_start.dt.strftime("%d/%m/%Y")
    out["tirp_start_time"] = new_start.dt.strftime("%H:%M:%S") + "+00:00"
    out["trip_end_"] = new_end.dt.strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"
    return out.drop(columns=["_orig_start", "_orig_end", "_shift"])


def seconds_cols(df: pd.DataFrame, prefix: str, level: int) -> pd.Series:
    col = f"{prefix}_level_{level}_sum"
    return df[col].fillna(0) if col in df else pd.Series(0, index=df.index)


def build_events_and_trips(df: pd.DataFrame, plates: pd.DataFrame,
                           drivers: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    plate_of = dict(zip(plates.vehicle_uuid, plates.license_plate))
    vno_of = dict(zip(plates.vehicle_uuid, plates.vehicle_no))
    dname_of = dict(zip(drivers.driver_uuid, drivers.driver_name))
    did_of = dict(zip(drivers.driver_uuid, drivers.driver_id))

    df = df.copy()
    df["win_start"] = df["_orig_start"] + pd.to_timedelta(df["grpby_seconds"] - 60, unit="s") + df["_shift"]
    speed = df["ME_Car_speed_mean"]

    # ---- per-window event tables -------------------------------------------------------
    event_frames = []
    # iDreams maps: *_sum columns = seconds spent at that level inside the 60 s window.
    # Levels that i-DREAMS counts as Normal Driving (level 1 of NORMAL_AT_LEVEL_1 types) are not events.
    for et, (prefix, _, _) in IDREAMS_TYPES.items():
        sec = {lv: seconds_cols(df, prefix, lv) for lv in (1, 2, 3)}
        min_lv = 2 if et in NORMAL_AT_LEVEL_1 else 1
        total = sum(sec[lv] for lv in (1, 2, 3) if lv >= min_lv)
        max_lv = np.select([sec[3] > 0, sec[2] > 0, (sec[1] > 0) & (min_lv == 1)], [3, 2, 1], default=0)
        m = max_lv > 0
        f = df.loc[m, ["trip_uuid_", "driver_uuid_", "vehicle_uuid_", "win_start"]].copy()
        f["event_type"] = et
        f["level"] = max_lv[m]
        f["occurrences"] = 1
        f["duration_s"] = total[m].astype(int)
        f["penalty"] = sum(sec[lv][m] * level_weight(et, lv) for lv in (1, 2, 3))
        f["speed_kmh"] = speed[m]
        event_frames.append(f)
    # harsh events: DEM_*_sum columns are SECONDS in state inside the window (all 9 columns sum to <= 60),
    # not event counts (see idream-notes/04-harsh-events-poc-issue.md) -> penalty in seconds, no x5.
    for et, (stem, _, _) in HARSH_TYPES.items():
        sec = {lv: df[f"DEM_evt_{stem}_lvl_{HARSH_LEVEL_COL[lv]}_sum"].fillna(0) for lv in (1, 2, 3)}
        total = sec[1] + sec[2] + sec[3]
        max_lv = np.select([sec[3] > 0, sec[2] > 0, sec[1] > 0], [3, 2, 1], default=0)
        m = max_lv > 0
        f = df.loc[m, ["trip_uuid_", "driver_uuid_", "vehicle_uuid_", "win_start"]].copy()
        f["event_type"] = et
        f["level"] = max_lv[m]
        f["occurrences"] = 1
        f["duration_s"] = total[m].astype(int)
        f["penalty"] = sum(sec[lv][m] * LEVEL_WEIGHT[lv] for lv in (1, 2, 3))
        f["speed_kmh"] = speed[m]
        event_frames.append(f)

    ev = pd.concat(event_frames, ignore_index=True).sort_values(["win_start", "event_type"])
    ev = ev.reset_index(drop=True)
    ev["event_id"] = np.arange(1, len(ev) + 1)
    ev["alert_code"] = [alert_code(e, l) for e, l in zip(ev.event_type, ev.level)]
    ev["severity"] = ev["level"].map(LEVEL_SEVERITY)
    ev["driver_id"] = ev.driver_uuid_.map(did_of)
    ev["driver_name"] = ev.driver_uuid_.map(dname_of)
    ev["license_plate"] = ev.vehicle_uuid_.map(plate_of)
    ev["occurred_at"] = ev["win_start"].dt.strftime("%Y-%m-%d %H:%M:%S+00")
    ev["speed_kmh"] = ev["speed_kmh"].round(1)
    ev = ev.rename(columns={"trip_uuid_": "trip_id"})
    penalty_by_trip = ev.groupby("trip_id").penalty.sum()
    events_out = ev[["event_id", "trip_id", "driver_id", "driver_name", "license_plate", "occurred_at",
                     "alert_code", "event_type", "level", "severity", "occurrences", "duration_s",
                     "speed_kmh"]]

    # ---- per-trip table ---------------------------------------------------------------
    rows = []
    for trip_id, g in df.groupby("trip_uuid_", sort=False):
        first = g.iloc[0]
        start = first["_orig_start"] + first["_shift"]
        end = first["_orig_end"] + first["_shift"]
        duration_s = int(g["grpby_seconds"].max())
        gps = g["GPS_distances_sum"]
        dist = gps.where(gps <= GPS_MAX_M_PER_MIN).sum(min_count=1)   # drop GPS-jump windows (P8)
        rec = dict(
            trip_id=trip_id,
            driver_id=did_of[first["driver_uuid_"]], driver_name=dname_of[first["driver_uuid_"]],
            vehicle_no=vno_of[first["vehicle_uuid_"]], license_plate=plate_of[first["vehicle_uuid_"]],
            vehicle_class=first["vehicle_class_"],
            trip_start=start.strftime("%Y-%m-%d %H:%M:%S+00"), trip_end=end.strftime("%Y-%m-%d %H:%M:%S+00"),
            source_trip_start=first["_orig_start"].strftime("%Y-%m-%d %H:%M:%S+00"),
            duration_s=duration_s, windows=len(g),
            distance_km=None if pd.isna(dist) else round(dist / 1000, 2),
            avg_speed_kmh=round(g["ME_Car_speed_mean"].mean(), 1),
        )
        for et, (prefix, _, _) in IDREAMS_TYPES.items():
            for lv in (1, 2, 3):
                rec[f"{et.lower()}_l{lv}_s"] = int(seconds_cols(g, prefix, lv).sum())
        for et, (stem, _, _) in HARSH_TYPES.items():
            for lv in (1, 2, 3):   # NOTE: seconds in state (column names kept for the DB schema)
                rec[f"{et.lower()}_l{lv}"] = int(g[f"DEM_evt_{stem}_lvl_{HARSH_LEVEL_COL[lv]}_sum"].fillna(0).sum())
        rows.append(rec)
    trips = pd.DataFrame(rows)
    trips["penalty_points"] = trips.trip_id.map(penalty_by_trip).fillna(0).round(1)
    hours = (trips.duration_s / 3600).clip(lower=1 / 60)
    trips["risk_score"] = (100 * trips.penalty_points / hours / RISK_SCALE).clip(upper=100).round(1)
    trips["risk_level"] = trips.risk_score.map(risk_band)
    trips = trips.sort_values("trip_start").reset_index(drop=True)
    return trips, events_out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--anchor-date", type=date.fromisoformat, default=None,
                    help="latest trip is placed on/just before this date (default: today, Asia/Bangkok)")
    ap.add_argument("--mode", choices=["compress", "shift"], default="compress")
    ap.add_argument("--window-days", type=int, default=52, help="compress mode: size of target window (52 = number of active days in the sample)")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    anchor = args.anchor_date or datetime.now(BKK).date()
    args.out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)

    print(f"[1/5] Loading {args.source}")
    df = load_sample(args.source)
    df["_shift"] = compute_trip_shifts(df, anchor, args.mode, args.window_days)
    print(f"      original span {df._orig_start.min()} .. {df._orig_end.max()}  | mode={args.mode} anchor={anchor}")
    last_end = (df._orig_end + df._shift).max()
    print(f"      new span      {(df._orig_start + df._shift).min()} .. {last_end}")
    if pd.Timestamp(last_end) > pd.Timestamp(datetime.now(BKK).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)):
        print("      NOTE: the last trip ends later today than the current time (future timestamps for today).")

    print("[2/5] Writing re-based copy of the sample CSV")
    build_shifted_csv(df).to_csv(args.out / "i-Dream-Sample_dataset.shifted.csv", index=False)

    print("[3/5] Building ID mappings (fake Thai plates / driver names)")
    plates = make_plate_mapping(df.vehicle_uuid_.unique().tolist(), rng)
    drivers = make_driver_mapping(df.driver_uuid_.unique().tolist(), rng)
    plates.to_csv(args.out / "mapping_vehicles.csv", index=False, encoding="utf-8-sig")
    drivers.to_csv(args.out / "mapping_drivers.csv", index=False, encoding="utf-8-sig")

    print("[4/5] Deriving driver_trip_histories + driver_events")
    trips, events = build_events_and_trips(df, plates, drivers)
    trips.to_csv(args.out / "driver_trip_histories.csv", index=False, encoding="utf-8")
    events.to_csv(args.out / "driver_events.csv", index=False, encoding="utf-8")

    print("[5/5] Writing alert code dictionary")
    build_alert_codes().to_csv(args.out / "alert_codes.csv", index=False, encoding="utf-8")
    import json
    (args.out / "risk_config.json").write_text(json.dumps(dict(
        level_weight=LEVEL_WEIGHT, normal_at_level_1=sorted(NORMAL_AT_LEVEL_1),
        gps_max_m_per_min=GPS_MAX_M_PER_MIN, harsh_unit="seconds", risk_scale_per_hour=RISK_SCALE,
        bands=[dict(min=m, level=n) for m, n in RISK_BANDS], anchor_date=str(anchor), mode=args.mode,
        window_days=args.window_days), indent=2))

    print(f"\nDone -> {args.out}")
    print(f"  trips={len(trips)}  events={len(events)}  drivers={len(drivers)}  vehicles={len(plates)}")
    print(f"  trip range {trips.trip_start.min()} .. {trips.trip_end.max()} (UTC)")
    print(trips.risk_level.value_counts().to_string())
    print("  risk_score describe:\n" + trips.risk_score.describe().round(1).to_string())


if __name__ == "__main__":
    main()
