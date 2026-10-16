"""Create collections, indexes, and bulk-load generated CSV data into MongoDB.

Usage:
  python scripts/seed_mongo.py
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import time

import pymongo

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "data" / "generated"
MONGO_URI = os.getenv("MONGO_URI", "mongodb://idream:idreampassword@localhost:27018/?authSource=admin")
MONGO_DB = os.getenv("MONGO_DB", "idream_fleet")


def parse_iso(dt_str: str) -> datetime | None:
    if not dt_str:
        return None
    # '2026-08-23 02:25:44+00'
    return datetime.fromisoformat(dt_str).astimezone(timezone.utc)


def seed():
    print(f"Connecting to MongoDB at {MONGO_URI} (DB: {MONGO_DB}) ...")
    client = pymongo.MongoClient(MONGO_URI)
    db = client[MONGO_DB]

    # 1. Alert Codes
    alert_csv = GEN / "alert_codes.csv"
    if not alert_csv.exists():
        sys.exit(f"{alert_csv} missing - run scripts/generate_data.py first")

    print("Loading alert_codes...")
    db.alert_codes.drop()
    alert_docs = []
    with open(alert_csv, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            alert_docs.append({
                "alert_code": row["alert_code"],
                "alert_no": row["alert_no"],
                "event_type": row["event_type"],
                "level": int(row["level"]),
                "severity": row["severity"],
                "name_th": row["name_th"],
                "name_en": row["name_en"],
                "source": row["source"],
            })
    if alert_docs:
        db.alert_codes.insert_many(alert_docs)
        db.alert_codes.create_index("alert_code", unique=True)
    print(f"Loaded {len(alert_docs)} alert_codes")

    # 2. Driver Trip Histories
    trip_csv = GEN / "driver_trip_histories.csv"
    print("Loading driver_trip_histories...")
    db.driver_trip_histories.drop()
    trip_docs = []
    with open(trip_csv, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            doc = {
                "trip_id": row["trip_id"],
                "driver_id": row["driver_id"],
                "driver_name": row["driver_name"],
                "vehicle_no": row["vehicle_no"],
                "license_plate": row["license_plate"],
                "vehicle_class": row["vehicle_class"],
                "trip_start": parse_iso(row["trip_start"]),
                "trip_end": parse_iso(row["trip_end"]),
                "source_trip_start": parse_iso(row["source_trip_start"]),
                "duration_s": int(float(row["duration_s"])),
                "windows": int(row["windows"]),
                "distance_km": float(row["distance_km"]) if row["distance_km"] else 0.0,
                "avg_speed_kmh": float(row["avg_speed_kmh"]) if row["avg_speed_kmh"] else 0.0,
                "penalty_points": float(row["penalty_points"]) if row["penalty_points"] else 0.0,
                "risk_score": float(row["risk_score"]) if row["risk_score"] else 0.0,
                "risk_level": row["risk_level"],
            }
            # Add detailed event counts/durations
            for k in [
                "headway_l1_s", "headway_l2_s", "headway_l3_s",
                "overtaking_l1_s", "overtaking_l2_s", "overtaking_l3_s",
                "speeding_l1_s", "speeding_l2_s", "speeding_l3_s",
                "fatigue_l1_s", "fatigue_l2_s", "fatigue_l3_s",
                "harsh_accel_l1", "harsh_accel_l2", "harsh_accel_l3",
                "harsh_brake_l1", "harsh_brake_l2", "harsh_brake_l3",
                "harsh_corner_l1", "harsh_corner_l2", "harsh_corner_l3",
            ]:
                if k in row:
                    doc[k] = float(row[k]) if "." in row[k] else int(row[k])
            trip_docs.append(doc)

    if trip_docs:
        db.driver_trip_histories.insert_many(trip_docs)
        db.driver_trip_histories.create_index("trip_id", unique=True)
        db.driver_trip_histories.create_index([("license_plate", pymongo.ASCENDING), ("trip_start", pymongo.ASCENDING)])
        db.driver_trip_histories.create_index([("driver_name", pymongo.ASCENDING), ("trip_start", pymongo.ASCENDING)])
        db.driver_trip_histories.create_index("trip_start")
    print(f"Loaded {len(trip_docs)} driver_trip_histories")

    # 3. Driver Events
    event_csv = GEN / "driver_events.csv"
    print("Loading driver_events (this may take a few seconds for ~120k rows)...")
    db.driver_events.drop()
    event_docs = []
    chunk_size = 20000
    total_events = 0
    t0 = time.time()
    with open(event_csv, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            event_docs.append({
                "event_id": int(row["event_id"]),
                "trip_id": row["trip_id"],
                "driver_id": row["driver_id"],
                "driver_name": row["driver_name"],
                "license_plate": row["license_plate"],
                "occurred_at": parse_iso(row["occurred_at"]),
                "alert_code": row["alert_code"],
                "event_type": row["event_type"],
                "level": int(row["level"]),
                "severity": row["severity"],
                "occurrences": int(row["occurrences"]),
                "duration_s": int(row["duration_s"]),
                "speed_kmh": float(row["speed_kmh"]) if row["speed_kmh"] else 0.0,
            })
            if len(event_docs) >= chunk_size:
                db.driver_events.insert_many(event_docs)
                total_events += len(event_docs)
                event_docs = []

        if event_docs:
            db.driver_events.insert_many(event_docs)
            total_events += len(event_docs)

    print(f"Loaded {total_events} driver_events in {time.time()-t0:.1f}s")
    print("Creating indexes on driver_events...")
    db.driver_events.create_index("trip_id")
    db.driver_events.create_index([("license_plate", pymongo.ASCENDING), ("occurred_at", pymongo.ASCENDING)])
    db.driver_events.create_index([("driver_name", pymongo.ASCENDING), ("occurred_at", pymongo.ASCENDING)])
    db.driver_events.create_index([("trip_id", pymongo.ASCENDING), ("event_type", pymongo.ASCENDING), ("occurred_at", pymongo.ASCENDING)])

    print("\nMongoDB seeding complete!")
    print(f"Collections in '{MONGO_DB}':", db.list_collection_names())
    for col in ["alert_codes", "driver_trip_histories", "driver_events"]:
        print(f" - {col}: {db[col].count_documents({}):,} documents")


if __name__ == "__main__":
    seed()
