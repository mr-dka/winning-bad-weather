-- Load one source-month into gold.fact_trip. Placeholders: source, period.
-- Runs inside a transaction after DELETE of the same source-month. Every lookup falls back to the unknown
-- member (0) or the not-applicable member (-1), so no trip is lost to a failed join.
INSERT INTO gold.fact_trip
WITH t AS (
    SELECT *, pickup_ts::DATE AS pickup_date,
           service_code IN ('HV0003', 'HV0005') AS is_hvfhv
    FROM silver.trips
    WHERE source = '{source}' AND source_period = '{period}' AND exclude_reason IS NULL
),
keyed AS (
    SELECT t.*,
           coalesce(d.date_key, 0) AS date_key,
           hour(t.pickup_ts) AS hour_key,
           coalesce(pz.zone_key, 0) AS pu_zone_key,
           coalesce(dz.zone_key, 0) AS do_zone_key,
           coalesce(s.service_key, 0) AS service_key,
           CASE WHEN t.source IN ('fhvhv', 'fhv') THEN -1 ELSE coalesce(rc.rate_code_key, 0) END AS rate_code_key,
           CASE WHEN t.source IN ('fhvhv', 'fhv') THEN -1 ELSE coalesce(pt.payment_type_key, 0) END AS payment_type_key,
           coalesce(w.weather_hour_key, 0) AS weather_hour_key,
           CASE WHEN NOT t.is_hvfhv THEN -1 ELSE coalesce(pr.pay_rule_key, 0) END AS pay_rule_key,
           pr.per_mile, pr.per_minute
    FROM t
    LEFT JOIN gold.dim_date d ON d.date_key = CAST(strftime(t.pickup_ts, '%Y%m%d') AS INTEGER)
    LEFT JOIN gold.dim_zone pz ON pz.zone_key = t.pu_zone_id AND pz.zone_key > 0
    LEFT JOIN gold.dim_zone dz ON dz.zone_key = t.do_zone_id AND dz.zone_key > 0
    LEFT JOIN gold.dim_service s ON s.service_code = t.service_code
                                AND t.pickup_date BETWEEN s.valid_from AND s.valid_to
    LEFT JOIN gold.dim_rate_code rc ON rc.rate_code_key = t.rate_code_id AND rc.rate_code_key > 0
    LEFT JOIN gold.dim_payment_type pt ON pt.payment_type_code = t.payment_type_id
    LEFT JOIN gold.dim_weather_hour w ON w.weather_hour_key = CAST(strftime(t.pickup_ts, '%Y%m%d%H') AS BIGINT)
    LEFT JOIN gold.dim_pay_rule pr ON t.is_hvfhv AND pr.pay_rule_key > 0
                                  AND pr.vehicle_class = CASE WHEN t.is_wav THEN 'WAV' ELSE 'non-WAV' END
                                  AND pr.area = CASE WHEN t.do_zone_id = 265 THEN 'out-of-town' ELSE 'in-town' END
                                  AND t.pickup_date BETWEEN pr.valid_from AND pr.valid_to
),
measured AS (
    SELECT *,
           CASE WHEN NOT warn_wait_outlier AND on_scene_ts >= request_ts
                THEN date_diff('second', request_ts, on_scene_ts) END AS wait_arrival,
           CASE WHEN NOT warn_wait_outlier AND pickup_ts >= on_scene_ts
                THEN date_diff('second', on_scene_ts, pickup_ts) END AS wait_curb,
           round(per_mile * trip_miles + per_minute * trip_minutes, 2) AS floor_amt
    FROM keyed
)
SELECT date_key, hour_key, pu_zone_key, do_zone_key, service_key, rate_code_key, payment_type_key,
       weather_hour_key, pay_rule_key,
       '{period}', dispatching_base_num, request_source,
       1, trip_miles, trip_minutes, base_fare, driver_pay, tips, tolls, cbd_congestion_fee,
       congestion_surcharge, airport_fee, total_amount, passenger_count,
       wait_arrival, wait_curb, floor_amt,
       CASE WHEN is_hvfhv THEN (driver_pay > base_fare)::INTEGER END,
       CASE WHEN floor_amt IS NOT NULL THEN (driver_pay < floor_amt - 0.01)::INTEGER END,
       CASE WHEN is_hvfhv THEN is_wav::INTEGER END,
       CASE WHEN is_hvfhv THEN is_shared::INTEGER END
FROM measured;
