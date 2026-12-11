-- Publish the gold star schema from the local warehouse to MotherDuck (cloud DuckDB).
-- Run in the DuckDB UI (python3 explore.py) after signing in to MotherDuck: there the local file is attached as
-- "warehouse" and MotherDuck databases sit beside it. Re-runnable: every table is replaced.
-- fact_trip (104M rows) stays local; the cloud copy holds the dimensions and the zone-hour aggregate.

CREATE DATABASE IF NOT EXISTS winning_bad_weather;
USE winning_bad_weather;
CREATE SCHEMA IF NOT EXISTS gold;

CREATE OR REPLACE TABLE gold.dim_date         AS FROM warehouse.gold.dim_date;
CREATE OR REPLACE TABLE gold.dim_hour         AS FROM warehouse.gold.dim_hour;
CREATE OR REPLACE TABLE gold.dim_zone         AS FROM warehouse.gold.dim_zone;
CREATE OR REPLACE TABLE gold.dim_service      AS FROM warehouse.gold.dim_service;
CREATE OR REPLACE TABLE gold.dim_rate_code    AS FROM warehouse.gold.dim_rate_code;
CREATE OR REPLACE TABLE gold.dim_payment_type AS FROM warehouse.gold.dim_payment_type;
CREATE OR REPLACE TABLE gold.dim_weather_hour AS FROM warehouse.gold.dim_weather_hour;
CREATE OR REPLACE TABLE gold.dim_pay_rule     AS FROM warehouse.gold.dim_pay_rule;
CREATE OR REPLACE TABLE gold.fact_zone_hour   AS FROM warehouse.gold.fact_zone_hour;

-- Same metric definitions as sql/24_gold_views.sql.
CREATE OR REPLACE VIEW gold.v_zone_hour AS
SELECT f.*, d.full_date, d.month_name, d.day_name, d.is_weekend, d.is_holiday,
       h.time_band, z.borough, z.zone_name, z.service_zone, z.is_airport, z.is_crz_approx,
       s.service_code, s.company, s.industry,
       w.precip_mm, w.rain_band, w.rain_band_analysis, w.is_raining, w.temp_c, w.is_heat
FROM gold.fact_zone_hour f
JOIN gold.dim_date d USING (date_key)
JOIN gold.dim_hour h USING (hour_key)
JOIN gold.dim_zone z ON z.zone_key = f.pu_zone_key
JOIN gold.dim_service s USING (service_key)
JOIN gold.dim_weather_hour w USING (weather_hour_key);

CREATE OR REPLACE VIEW gold.v_metrics_by_rain AS
WITH hours AS (
    SELECT rain_band_analysis, count(*) AS band_hours
    FROM gold.dim_weather_hour
    WHERE weather_hour_key > 0
      AND hour_local IN (SELECT DISTINCT w.hour_local FROM gold.fact_zone_hour f
                         JOIN gold.dim_weather_hour w USING (weather_hour_key))
    GROUP BY 1
)
SELECT company, v.rain_band_analysis,
       any_value(band_hours) AS band_hours,
       sum(trip_count) AS trips,
       round(sum(trip_count) / any_value(band_hours), 1) AS trips_per_hour,
       round(1 - sum(driver_pay_sum) / nullif(sum(base_fare_sum), 0), 4) AS take_rate,
       round(sum(negative_take_count) / nullif(sum(driver_pay_count), 0), 4) AS negative_take_share,
       round(sum(below_floor_count) / nullif(sum(floor_trip_count), 0), 4) AS below_floor_share,
       round(sum(driver_pay_sum) / nullif(sum(driver_pay_count), 0), 2) AS avg_driver_pay,
       round(sum(wait_to_arrival_sec_sum) / nullif(sum(wait_to_arrival_count), 0) / 60, 2) AS avg_wait_min
FROM gold.v_zone_hour v
JOIN hours USING (rain_band_analysis)
GROUP BY ALL;

CREATE OR REPLACE VIEW gold.v_lyft_share_by_rain AS
SELECT rain_band_analysis,
       sum(trip_count) FILTER (WHERE service_code = 'HV0005') AS lyft_trips,
       sum(trip_count) FILTER (WHERE service_code = 'HV0003') AS uber_trips,
       round(sum(trip_count) FILTER (WHERE service_code = 'HV0005')
             / sum(trip_count) FILTER (WHERE service_code IN ('HV0003', 'HV0005')), 4) AS lyft_share
FROM gold.v_zone_hour
GROUP BY 1;

-- Rain vs matched dry hours (D6 method, 95% day-bootstrap intervals), for the MotherDuck Dive.
-- Written by `python3 run.py export` to docs/dashboard/matched.json; path is relative to the project folder,
-- where explore.py runs.
CREATE OR REPLACE TABLE gold.rain_effect_matched AS
SELECT r.band, r.company, r.metric, r.unit, r.value, r.expected, r.ci_low, r.ci_high
FROM (SELECT unnest(rows) AS r FROM read_json('docs/dashboard/matched.json'));

-- Check: cloud totals must equal local totals.
SELECT (SELECT sum(trip_count) FROM gold.fact_zone_hour)           AS cloud_trips,
       (SELECT sum(trip_count) FROM warehouse.gold.fact_zone_hour) AS local_trips;
