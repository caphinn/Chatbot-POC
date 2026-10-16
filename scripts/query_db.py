"""Query both PostgreSQL (Chat Sessions) and MongoDB (Fleet Data) directly.

Usage:
  python scripts/query_db.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app import config
import psycopg
from psycopg.rows import dict_row
import pymongo


def main():
    print("=" * 60)
    print("1. POSTGRESQL (Chatbot Sessions & Thread Checkpoints)")
    print(f"   Connecting to: {config.POSTGRES_DSN} ...")
    print("=" * 60)
    conn = psycopg.connect(config.POSTGRES_DSN, row_factory=dict_row)
    with conn.cursor() as cur:
        # Table counts
        for tbl in ["checkpoints", "checkpoint_blobs", "checkpoint_writes"]:
            cur.execute(f"SELECT COUNT(*) AS cnt FROM {tbl}")
            count = cur.fetchone()["cnt"]
            print(f"Table '{tbl}': {count:,} rows")

        # Distinct threads
        cur.execute("SELECT COUNT(DISTINCT thread_id) AS thread_count FROM checkpoints")
        thread_cnt = cur.fetchone()["thread_count"]
        print(f"Total Unique Chat Threads: {thread_cnt}")

        # Sample checkpoint rows
        print("\n--- SAMPLE CHAT CHECKPOINTS (TOP 3) ---")
        cur.execute("""
            SELECT thread_id, checkpoint_id, checkpoint_ns
            FROM checkpoints
            ORDER BY checkpoint_id DESC
            LIMIT 3;
        """)
        for r in cur.fetchall():
            print(dict(r))
    conn.close()

    print("\n" + "=" * 60)
    print("2. MONGODB (Fleet Operational & Driver Data)")
    print(f"   Connecting to: {config.MONGO_URI} (DB: {config.MONGO_DB}) ...")
    print("=" * 60)
    client = pymongo.MongoClient(config.MONGO_URI)
    db = client[config.MONGO_DB]

    # Document counts
    for col in ["alert_codes", "driver_trip_histories", "driver_events"]:
        count = db[col].count_documents({})
        print(f"Collection '{col}': {count:,} documents")

    # Sample driver_trip_histories
    print("\n--- SAMPLE TRIPS (3 DOCUMENTS) ---")
    for doc in db.driver_trip_histories.find().sort("trip_start", pymongo.DESCENDING).limit(3):
        sample = {
            "trip_id": doc["trip_id"],
            "driver_name": doc["driver_name"],
            "license_plate": doc["license_plate"],
            "trip_start": doc["trip_start"].isoformat(),
            "duration_min": round(doc["duration_s"] / 60.0, 1),
            "distance_km": doc["distance_km"],
            "risk_score": doc["risk_score"],
            "risk_level": doc["risk_level"],
        }
        print(sample)

    # Sample high severity driver_events
    print("\n--- SAMPLE HIGH-SEVERITY EVENTS (3 DOCUMENTS) ---")
    for doc in db.driver_events.find({"severity": "HIGH"}).sort("occurred_at", pymongo.DESCENDING).limit(3):
        sample = {
            "event_id": doc["event_id"],
            "trip_id": doc["trip_id"],
            "occurred_at": doc["occurred_at"].isoformat(),
            "alert_code": doc["alert_code"],
            "severity": doc["severity"],
            "speed_kmh": doc["speed_kmh"],
        }
        print(sample)

    print("\nDone checking both databases!")


if __name__ == "__main__":
    main()
