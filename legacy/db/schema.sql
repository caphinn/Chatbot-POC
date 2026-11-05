-- Schema for the i-Dreams chatbot POC. Re-runnable (drops + recreates).
DROP TABLE IF EXISTS driver_events;
DROP TABLE IF EXISTS driver_trip_histories;
DROP TABLE IF EXISTS alert_codes;

CREATE TABLE alert_codes (
    alert_code  TEXT PRIMARY KEY,         -- e.g. SPEEDING_L2
    alert_no    TEXT NOT NULL UNIQUE,     -- production-style number, e.g. A0302 (type 03, level 2)
    event_type  TEXT NOT NULL,            -- HEADWAY | OVERTAKING | SPEEDING | FATIGUE | HARSH_*
    level       SMALLINT NOT NULL,        -- 1..3
    severity    TEXT NOT NULL,            -- LOW | MEDIUM | HIGH
    name_th     TEXT NOT NULL,
    name_en     TEXT NOT NULL,
    source      TEXT NOT NULL
);

-- One row per trip (derived from the per-minute i-Dreams rows)
CREATE TABLE driver_trip_histories (
    trip_id            TEXT PRIMARY KEY,
    driver_id          TEXT NOT NULL,     -- D001.. (mapped from driver_uuid_)
    driver_name        TEXT NOT NULL,     -- fake Thai name
    vehicle_no         TEXT NOT NULL,     -- V001.. (mapped from vehicle_uuid_)
    license_plate      TEXT NOT NULL,     -- fake Thai plate
    vehicle_class      TEXT,
    trip_start         TIMESTAMPTZ NOT NULL,
    trip_end           TIMESTAMPTZ NOT NULL,
    source_trip_start  TIMESTAMPTZ,       -- original timestamp in the i-Dreams sample
    duration_s         INTEGER NOT NULL,
    windows            INTEGER,
    distance_km        NUMERIC(10,2),     -- NULL when GPS missing for the whole trip
    avg_speed_kmh      NUMERIC(6,1),
    -- iDreams maps: seconds spent at level 1/2/3 during the trip
    headway_l1_s INTEGER, headway_l2_s INTEGER, headway_l3_s INTEGER,
    overtaking_l1_s INTEGER, overtaking_l2_s INTEGER, overtaking_l3_s INTEGER,
    speeding_l1_s INTEGER, speeding_l2_s INTEGER, speeding_l3_s INTEGER,
    fatigue_l1_s INTEGER, fatigue_l2_s INTEGER, fatigue_l3_s INTEGER,
    -- harsh driving events: SECONDS in state at level 1(L)/2(M)/3(H) (column names kept; not event counts)
    harsh_accel_l1 INTEGER, harsh_accel_l2 INTEGER, harsh_accel_l3 INTEGER,
    harsh_brake_l1 INTEGER, harsh_brake_l2 INTEGER, harsh_brake_l3 INTEGER,
    harsh_corner_l1 INTEGER, harsh_corner_l2 INTEGER, harsh_corner_l3 INTEGER,
    penalty_points     NUMERIC(14,1) NOT NULL,   -- see docs: risk score formula
    risk_score         NUMERIC(5,1) NOT NULL,    -- 0..100 (trip level)
    risk_level         TEXT NOT NULL             -- LOW | MEDIUM | HIGH
);
CREATE INDEX ix_trip_plate_time  ON driver_trip_histories (license_plate, trip_start);
CREATE INDEX ix_trip_driver_time ON driver_trip_histories (driver_id, trip_start);

-- One row per detected event (per minute window and event type)
CREATE TABLE driver_events (
    event_id       BIGINT PRIMARY KEY,
    trip_id        TEXT NOT NULL REFERENCES driver_trip_histories(trip_id),
    driver_id      TEXT NOT NULL,
    driver_name    TEXT NOT NULL,
    license_plate  TEXT NOT NULL,
    occurred_at    TIMESTAMPTZ NOT NULL,
    alert_code     TEXT NOT NULL REFERENCES alert_codes(alert_code),
    event_type     TEXT NOT NULL,
    level          SMALLINT NOT NULL,
    severity       TEXT NOT NULL,
    occurrences    INTEGER NOT NULL,       -- 1 per window (harsh and iDreams maps); count 'times' with episodes, not this column
    duration_s     INTEGER NOT NULL,       -- seconds in the event's levels inside the window (headway/overtaking/speeding: level>=2; fatigue/harsh: level>=1)
    speed_kmh      NUMERIC(6,1)
);
CREATE INDEX ix_evt_plate_time  ON driver_events (license_plate, occurred_at);
CREATE INDEX ix_evt_driver_time ON driver_events (driver_id, occurred_at);
CREATE INDEX ix_evt_trip        ON driver_events (trip_id, occurred_at);
CREATE INDEX ix_evt_code        ON driver_events (alert_code);
