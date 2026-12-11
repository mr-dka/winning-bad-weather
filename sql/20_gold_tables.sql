-- Gold (DDS): star schema. Key conventions on every dimension:
--   0 = unknown member (value missing or not in the reference list)
--  -1 = not applicable (the source never reports this attribute, e.g. rate code on an Uber trip)

CREATE TABLE IF NOT EXISTS gold.dim_date (
    date_key        INTEGER PRIMARY KEY,   -- yyyymmdd
    full_date       DATE,
    year            INTEGER,
    month           INTEGER,
    month_name      VARCHAR,
    day_of_month    INTEGER,
    day_of_week     INTEGER,               -- 1 = Monday
    day_name        VARCHAR,
    is_weekend      BOOLEAN,
    is_holiday      BOOLEAN,               -- US federal holiday (observed date)
    holiday_name    VARCHAR
);

CREATE TABLE IF NOT EXISTS gold.dim_hour (
    hour_key        INTEGER PRIMARY KEY,   -- 0-23, local clock hour of pickup
    hour_label      VARCHAR,
    time_band       VARCHAR                -- Overnight, AM peak, Midday, PM peak, Evening
);

CREATE TABLE IF NOT EXISTS gold.dim_zone (
    zone_key        INTEGER PRIMARY KEY,   -- TLC LocationID; 0 = unknown (264, NULL or not in lookup)
    location_id     INTEGER,
    borough         VARCHAR,
    zone_name       VARCHAR,
    service_zone    VARCHAR,
    is_airport      BOOLEAN,
    is_crz_approx   BOOLEAN,               -- derived from yellow CBD-fee pickups, see DESIGN.md section 4
    updated_at      TIMESTAMP
);

CREATE TABLE IF NOT EXISTS gold.dim_service (
    service_key     INTEGER PRIMARY KEY,
    service_code    VARCHAR,               -- natural key: HV0003, HV0005, YELLOW, GREEN, FHV
    company         VARCHAR,
    industry        VARCHAR,
    source          VARCHAR,               -- TLC file family the trips come from
    valid_from      DATE,                  -- Type 2: license validity
    valid_to        DATE,
    is_current      BOOLEAN
);

CREATE TABLE IF NOT EXISTS gold.dim_rate_code (
    rate_code_key   INTEGER PRIMARY KEY,   -- TLC RatecodeID where reported
    rate_code_name  VARCHAR
);

CREATE TABLE IF NOT EXISTS gold.dim_payment_type (
    payment_type_key   INTEGER PRIMARY KEY,   -- TLC code + 1, because TLC uses 0 for Flex Fare
    payment_type_code  INTEGER,
    payment_type_name  VARCHAR,
    is_app_priced      BOOLEAN                -- Flex Fare: upfront price agreed in an app, no meter
);

CREATE TABLE IF NOT EXISTS gold.dim_weather_hour (
    weather_hour_key   BIGINT PRIMARY KEY,    -- yyyymmddhh, local
    hour_local         TIMESTAMP,
    precip_mm          DOUBLE,
    rain_band          VARCHAR,               -- dry, light, moderate, heavy (NWS mm/hr)
    rain_band_analysis VARCHAR,               -- dry, light, moderate_or_heavy (used in D6)
    is_raining         BOOLEAN,
    temp_c             DOUBLE,
    temp_f             DOUBLE,
    is_heat            BOOLEAN                -- >= 32 C (about 90 F)
);

CREATE TABLE IF NOT EXISTS gold.dim_pay_rule (
    pay_rule_key    INTEGER PRIMARY KEY,
    rule_version    VARCHAR,               -- natural key part 1
    vehicle_class   VARCHAR,               -- natural key part 2: non-WAV | WAV
    area            VARCHAR,               -- natural key part 3: in-town | out-of-town
    per_mile        DOUBLE,
    per_minute      DOUBLE,
    valid_from      DATE,                  -- Type 2: rule in force from / to
    valid_to        DATE,
    is_current      BOOLEAN,
    evidence        VARCHAR
);

-- Atomic fact: one row per completed trip that passed silver (exclude_reason IS NULL).
CREATE TABLE IF NOT EXISTS gold.fact_trip (
    date_key              INTEGER  NOT NULL,
    hour_key              INTEGER  NOT NULL,
    pu_zone_key           INTEGER  NOT NULL,
    do_zone_key           INTEGER  NOT NULL,
    service_key           INTEGER  NOT NULL,
    rate_code_key         INTEGER  NOT NULL,
    payment_type_key      INTEGER  NOT NULL,
    weather_hour_key      BIGINT   NOT NULL,
    pay_rule_key          INTEGER  NOT NULL,
    source_period         VARCHAR  NOT NULL,   -- degenerate: file month, used for incremental rebuilds
    dispatching_base_num  VARCHAR,             -- degenerate
    request_source        VARCHAR,             -- degenerate: app that booked a taxi trip (undocumented)
    trip_count            INTEGER  NOT NULL,
    trip_miles            DOUBLE,
    trip_minutes          DOUBLE,
    base_fare             DOUBLE,
    driver_pay            DOUBLE,
    tips                  DOUBLE,
    tolls                 DOUBLE,
    cbd_congestion_fee    DOUBLE,
    congestion_surcharge  DOUBLE,
    airport_fee           DOUBLE,
    total_amount          DOUBLE,
    passenger_count       INTEGER,
    wait_to_arrival_sec   INTEGER,             -- request -> driver on scene; NULL for wait outliers
    wait_curb_sec         INTEGER,             -- on scene -> pickup; NULL for wait outliers
    min_pay_floor         DOUBLE,              -- per-trip TLC formula; NULL where no rate applies
    is_negative_take      INTEGER,             -- 1 = driver paid more than the rider's base fare
    is_below_floor        INTEGER,             -- 1 = driver_pay below the per-trip formula
    is_wav                INTEGER,
    is_shared             INTEGER
);

-- Aggregate fact: service x pickup zone x local pickup hour, built from fact_trip only.
-- Sparse measures carry their own trip count so averages divide by the right denominator.
CREATE TABLE IF NOT EXISTS gold.fact_zone_hour (
    date_key                   INTEGER NOT NULL,
    hour_key                   INTEGER NOT NULL,
    pu_zone_key                INTEGER NOT NULL,
    service_key                INTEGER NOT NULL,
    weather_hour_key           BIGINT  NOT NULL,
    trip_count                 BIGINT  NOT NULL,
    trip_miles_sum             DOUBLE,
    trip_miles_count           BIGINT,
    trip_minutes_sum           DOUBLE,
    base_fare_sum              DOUBLE,
    base_fare_count            BIGINT,
    driver_pay_sum             DOUBLE,
    driver_pay_count           BIGINT,
    tips_sum                   DOUBLE,
    cbd_fee_sum                DOUBLE,
    cbd_fee_count              BIGINT,
    wait_to_arrival_sec_sum    BIGINT,
    wait_to_arrival_count      BIGINT,
    negative_take_count        BIGINT,
    min_pay_floor_sum          DOUBLE,
    below_floor_count          BIGINT,
    floor_trip_count           BIGINT,
    wav_trip_count             BIGINT,
    PRIMARY KEY (date_key, hour_key, pu_zone_key, service_key)
);

-- Which silver build each gold month came from; a newer silver build triggers a rebuild.
CREATE TABLE IF NOT EXISTS control.gold_build (
    source            VARCHAR   NOT NULL,
    period            VARCHAR   NOT NULL,
    silver_built_at   TIMESTAMP NOT NULL,
    fact_rows         BIGINT    NOT NULL,
    built_at          TIMESTAMP NOT NULL,
    PRIMARY KEY (source, period)
);
