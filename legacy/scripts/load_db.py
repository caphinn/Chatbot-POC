"""LEGACY (not used by the app): create the fleet schema in Postgres and bulk-load the generated CSVs.

The app now reads fleet data from MongoDB (scripts/seed_mongo.py). Kept for reference only.

  python legacy/scripts/load_db.py                # uses DATABASE_URL or the docker-compose default
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[2]
GEN = ROOT / "data" / "generated"
DSN = os.getenv("DATABASE_URL", "postgresql://idream:idream@localhost:5433/idream")

LOADS = [  # table, csv file
    ("alert_codes", "alert_codes.csv"),
    ("driver_trip_histories", "driver_trip_histories.csv"),
    ("driver_events", "driver_events.csv"),
]


def connect(retries: int = 30):
    for i in range(retries):
        try:
            return psycopg2.connect(DSN)
        except psycopg2.OperationalError as e:
            if i == retries - 1:
                raise
            print(f"waiting for postgres... ({e.__class__.__name__})")
            time.sleep(2)


def main() -> None:
    for _, f in LOADS:
        if not (GEN / f).exists():
            sys.exit(f"{GEN / f} missing - run scripts/generate_data.py first")
    conn = connect()
    with conn, conn.cursor() as cur:
        cur.execute((ROOT / "legacy" / "db" / "schema.sql").read_text(encoding="utf-8"))
        for table, f in LOADS:
            with open(GEN / f, encoding="utf-8") as fh:
                cur.copy_expert(f"COPY {table} FROM STDIN WITH (FORMAT csv, HEADER true)", fh)
            cur.execute(f"SELECT count(*) FROM {table}")
            print(f"loaded {table:24s} {cur.fetchone()[0]:>8} rows")
        cur.execute("ANALYZE")
    conn.close()


if __name__ == "__main__":
    main()
