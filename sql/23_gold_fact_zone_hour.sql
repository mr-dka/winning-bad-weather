-- Rebuild one source-month of gold.fact_zone_hour from gold.fact_trip. Placeholders: source, period.
-- Runs in the same transaction as the fact_trip load, after deleting this source-month's aggregate rows.
INSERT INTO gold.fact_zone_hour
SELECT date_key, hour_key, pu_zone_key, f.service_key, weather_hour_key,
       count(*),
       sum(trip_miles), count(trip_miles),
       sum(trip_minutes),
       sum(base_fare), count(base_fare),
       sum(driver_pay), count(driver_pay),
       sum(tips),
       sum(cbd_congestion_fee), count(cbd_congestion_fee),
       sum(wait_to_arrival_sec), count(wait_to_arrival_sec),
       sum(is_negative_take),
       sum(min_pay_floor), sum(is_below_floor), count(is_below_floor),
       sum(is_wav)
FROM gold.fact_trip f
JOIN gold.dim_service s ON s.service_key = f.service_key
WHERE f.source_period = '{period}' AND s.source = '{source}'
GROUP BY ALL;
