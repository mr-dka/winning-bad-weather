-- Load one source-month into silver.trips. Placeholders: source, period, and the conformed SELECT
-- generated from the source-to-target mapping in pipeline/build_silver.py.
-- Runs inside a transaction after DELETE of the same source-month, so a rebuild replaces the month as a unit.
INSERT INTO silver.trips
WITH conformed AS (
    {conformed}
),
ranked AS (
    SELECT *,
           -- TLC has no trip ID, so a duplicate is a row identical on every identifying column
           row_number() OVER (PARTITION BY hash(service_code, dispatching_base_num, pickup_ts, dropoff_ts,
                                                request_ts, pu_zone_id, do_zone_id, trip_miles, base_fare,
                                                driver_pay, total_amount, tips)
                              -- yellow VendorID 1 publishes some trips twice: a complete record and a stub with
                              -- payment_type 0 and NULL rate code/passengers. Keep the complete record.
                              ORDER BY rate_code_id IS NULL, payment_type_id = 0, passenger_count IS NULL,
                                       request_source IS NULL) AS dup_rank
    FROM conformed
)
SELECT '{source}', '{period}',
       service_code, dispatching_base_num, request_source, pickup_ts, dropoff_ts, request_ts, on_scene_ts,
       pu_zone_id, do_zone_id, trip_miles, trip_minutes, base_fare, driver_pay, tips, tolls,
       cbd_congestion_fee, congestion_surcharge, airport_fee, total_amount, rate_code_id, payment_type_id,
       passenger_count, is_wav, is_shared,
       CASE
           WHEN pickup_ts IS NULL OR strftime(pickup_ts, '%Y-%m') <> '{period}' THEN 'pickup_outside_file_month'
           WHEN dropoff_ts < pickup_ts                                         THEN 'dropoff_before_pickup'
           WHEN dropoff_ts > pickup_ts + INTERVAL 6 HOUR                       THEN 'duration_over_6h'
           WHEN base_fare < 0 OR driver_pay < 0 OR total_amount < 0            THEN 'negative_amount'
           WHEN dup_rank > 1                                                   THEN 'duplicate'
       END AS exclude_reason,
       -- 265 "Outside of NYC" is a real location (it sets the out-of-town pay rate); 264 is "Unknown"
       coalesce(pu_zone_id NOT BETWEEN 1 AND 265 OR pu_zone_id = 264
                OR do_zone_id NOT BETWEEN 1 AND 265 OR do_zone_id = 264, true) AS warn_zone_unknown,
       coalesce(request_ts IS NOT NULL
                AND (pickup_ts < request_ts OR pickup_ts > request_ts + INTERVAL 60 MINUTE
                     OR on_scene_ts > request_ts + INTERVAL 60 MINUTE OR on_scene_ts > pickup_ts), false) AS warn_wait_outlier,
       coalesce(driver_pay > base_fare, false) AS warn_negative_take,
       coalesce(trip_miles = 0, false) AS warn_zero_distance
FROM ranked;
