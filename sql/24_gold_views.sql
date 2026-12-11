-- Light semantic layer: each business metric is defined once here, from the glossary, and every report reads
-- these views instead of re-deriving the formula.
--   take rate          = 1 - driver pay / rider base fare        (HVFHV only; tips and fees excluded)
--   negative-take share = trips where driver pay > base fare / trips with both reported
--   below-floor share  = trips with driver pay under the per-trip TLC formula / trips with a rate
--   wait to arrival    = request -> driver on scene, minutes      (HVFHV only)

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

-- Core metrics by company and rain band. Trips per hour normalizes for rain bands having very different
-- numbers of hours (2,695 dry vs 50 moderate-or-heavy).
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

-- Lyft's share of app-dispatched (Uber + Lyft) trips, by rain band.
CREATE OR REPLACE VIEW gold.v_lyft_share_by_rain AS
SELECT rain_band_analysis,
       sum(trip_count) FILTER (WHERE service_code = 'HV0005') AS lyft_trips,
       sum(trip_count) FILTER (WHERE service_code = 'HV0003') AS uber_trips,
       round(sum(trip_count) FILTER (WHERE service_code = 'HV0005')
             / sum(trip_count) FILTER (WHERE service_code IN ('HV0003', 'HV0005')), 4) AS lyft_share
FROM gold.v_zone_hour
GROUP BY 1;

-- Reconciliation, gold side: silver kept rows = fact_trip rows = trips summed in fact_zone_hour.
CREATE OR REPLACE VIEW control.reconciliation_gold AS
WITH s AS (
    SELECT source, source_period AS period, count(*) AS silver_kept
    FROM silver.trips WHERE exclude_reason IS NULL GROUP BY ALL
),
f AS (
    SELECT d.source, f.source_period AS period, count(*) AS fact_trip_rows,
           count(*) FILTER (WHERE f.pu_zone_key = 0) AS unknown_pu_zone,
           count(*) FILTER (WHERE f.weather_hour_key = 0) AS unknown_weather,
           count(*) FILTER (WHERE f.pay_rule_key = 0) AS unknown_pay_rule
    FROM gold.fact_trip f JOIN gold.dim_service d USING (service_key) GROUP BY ALL
),
z AS (
    SELECT d.source, strftime(strptime(f.date_key::VARCHAR, '%Y%m%d'), '%Y-%m') AS period,
           sum(f.trip_count) AS zone_hour_trips
    FROM gold.fact_zone_hour f JOIN gold.dim_service d USING (service_key) GROUP BY ALL
)
SELECT s.source, s.period, s.silver_kept, f.fact_trip_rows, z.zone_hour_trips,
       f.unknown_pu_zone, f.unknown_weather, f.unknown_pay_rule,
       s.silver_kept = f.fact_trip_rows AND f.fact_trip_rows = z.zone_hour_trips AS balanced
FROM s
LEFT JOIN f USING (source, period)
LEFT JOIN z USING (source, period);
