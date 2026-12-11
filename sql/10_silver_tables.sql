-- Silver (NDS): every trip from every source in one conformed shape. Rows are never deleted for quality:
-- exclude_reason marks rows kept out of gold, and the warn_* flags mark rows loaded but worth reporting.
CREATE TABLE IF NOT EXISTS silver.trips (
    source                VARCHAR   NOT NULL,   -- green | yellow | fhv | fhvhv
    source_period         VARCHAR   NOT NULL,   -- YYYY-MM of the file the row came from
    service_code          VARCHAR   NOT NULL,   -- HV0003 Uber, HV0005 Lyft, YELLOW, GREEN, FHV
    dispatching_base_num  VARCHAR,
    request_source        VARCHAR,              -- taxi only, 2026+: app that booked the trip (undocumented by TLC)
    pickup_ts             TIMESTAMP,
    dropoff_ts            TIMESTAMP,
    request_ts            TIMESTAMP,            -- HVFHV only
    on_scene_ts           TIMESTAMP,            -- HVFHV only
    pu_zone_id            INTEGER,
    do_zone_id            INTEGER,
    trip_miles            DOUBLE,               -- not reported by FHV
    trip_minutes          DOUBLE,
    base_fare             DOUBLE,               -- HVFHV base_passenger_fare; taxi fare_amount (not comparable)
    driver_pay            DOUBLE,               -- HVFHV only
    tips                  DOUBLE,
    tolls                 DOUBLE,
    cbd_congestion_fee    DOUBLE,               -- NULL = not applicable (FHV), 0 = not charged
    congestion_surcharge  DOUBLE,
    airport_fee           DOUBLE,
    total_amount          DOUBLE,               -- taxi only
    rate_code_id          INTEGER,              -- taxi only
    payment_type_id       INTEGER,              -- taxi only
    passenger_count       INTEGER,              -- taxi only
    is_wav                BOOLEAN,              -- HVFHV only: wheelchair-accessible vehicle
    is_shared             BOOLEAN,              -- HVFHV only
    exclude_reason        VARCHAR,              -- NULL = goes to gold
    warn_zone_unknown     BOOLEAN   NOT NULL,
    warn_wait_outlier     BOOLEAN   NOT NULL,
    warn_negative_take    BOOLEAN   NOT NULL,
    warn_zero_distance    BOOLEAN   NOT NULL
);

-- Which bronze file version each silver month was built from; a changed SHA-256 triggers a rebuild.
CREATE TABLE IF NOT EXISTS control.silver_build (
    source          VARCHAR   NOT NULL,
    period          VARCHAR   NOT NULL,
    bronze_sha256   VARCHAR   NOT NULL,
    rows_in         BIGINT    NOT NULL,
    rows_excluded   BIGINT    NOT NULL,
    built_at        TIMESTAMP NOT NULL,
    PRIMARY KEY (source, period)
);
-- Fingerprint of the cleaning SQL + source-to-target mapping; a changed rule also triggers a rebuild.
ALTER TABLE control.silver_build ADD COLUMN IF NOT EXISTS rules_sha256 VARCHAR;

-- One row per local clock hour at Central Park.
CREATE TABLE IF NOT EXISTS silver.weather_hour (
    hour_local                TIMESTAMP PRIMARY KEY,   -- America/New_York, hour beginning
    utc_hours                 INTEGER   NOT NULL,      -- 2 for the repeated hour when daylight saving ends
    precip_mm                 DOUBLE    NOT NULL,      -- latest routine (FM15) report per UTC hour; 0 if none
    temp_c                    DOUBLE,
    n_reports                 INTEGER   NOT NULL,
    n_routine_precip_reports  INTEGER   NOT NULL,
    built_at                  TIMESTAMP NOT NULL
);
