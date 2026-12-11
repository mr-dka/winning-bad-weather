-- Department marts (the "spokes" of the hub-and-spoke design).
-- The hub is the shared core: silver (NDS) plus the gold star schema with its conformed dimensions.
-- Each department gets its own schema of views over gold, so every mart uses the same definitions
-- (take rate, wait, wet hour) from gold.v_zone_hour. A new department is added as a new schema here.
-- In production (Snowflake), each schema is granted only to that department's role, e.g.
--   GRANT USAGE ON SCHEMA mart_finance TO ROLE FINANCE_ANALYST;
-- and driver-pay columns are masked for roles that should not see them.

CREATE SCHEMA IF NOT EXISTS mart_pricing;
CREATE SCHEMA IF NOT EXISTS mart_driver_ops;
CREATE SCHEMA IF NOT EXISTS mart_rider_experience;
CREATE SCHEMA IF NOT EXISTS mart_finance;

-- Pricing: how much of each fare each company keeps, by rain band, borough and time of day.
CREATE OR REPLACE VIEW mart_pricing.v_take_rate AS
SELECT company, rain_band_analysis, borough, time_band, month_name,
       sum(trip_count)                                         AS trips,
       sum(base_fare_sum)                                      AS base_fare,
       sum(driver_pay_sum)                                     AS driver_pay,
       sum(driver_pay_count)                                   AS paid_trips,
       sum(negative_take_count)                                AS negative_take_trips,
       1 - sum(driver_pay_sum) / nullif(sum(base_fare_sum), 0) AS take_rate,
       sum(negative_take_count)::DOUBLE / nullif(sum(driver_pay_count), 0) AS negative_take_share
FROM gold.v_zone_hour
WHERE company IN ('Uber', 'Lyft')
GROUP BY ALL;

-- Driver Ops: pay per trip-minute and share of trips under the TLC per-trip floor.
CREATE OR REPLACE VIEW mart_driver_ops.v_driver_pay AS
SELECT company, rain_band_analysis, borough, time_band, month_name,
       sum(trip_count)                                              AS trips,
       sum(driver_pay_sum)                                          AS driver_pay,
       sum(trip_minutes_sum)                                        AS trip_minutes,
       sum(driver_pay_count)                                        AS paid_trips,
       sum(below_floor_count)                                       AS below_floor_trips,
       sum(floor_trip_count)                                        AS floor_checked_trips,
       sum(driver_pay_sum) / nullif(sum(trip_minutes_sum), 0)       AS pay_per_trip_minute,
       sum(driver_pay_sum) / nullif(sum(driver_pay_count), 0)       AS pay_per_trip,
       sum(below_floor_count)::DOUBLE / nullif(sum(floor_trip_count), 0) AS below_floor_share
FROM gold.v_zone_hour
WHERE company IN ('Uber', 'Lyft')
GROUP BY ALL;

-- Rider Experience: request-to-arrival wait, by borough and time band.
CREATE OR REPLACE VIEW mart_rider_experience.v_waits AS
SELECT company, rain_band_analysis, borough, time_band, month_name,
       sum(wait_to_arrival_count)                                              AS trips_with_wait,
       sum(wait_to_arrival_sec_sum)                                            AS wait_seconds,
       sum(wait_to_arrival_sec_sum) / nullif(sum(wait_to_arrival_count), 0) / 60 AS wait_minutes
FROM gold.v_zone_hour
WHERE company IN ('Uber', 'Lyft')
GROUP BY ALL;

-- Finance (an example of a second Lyft department joining the same hub): monthly unit economics.
CREATE OR REPLACE VIEW mart_finance.v_monthly_economics AS
SELECT month_name, company,
       sum(trip_count)                                         AS trips,
       sum(base_fare_sum)                                      AS gross_base_fare,
       sum(driver_pay_sum)                                     AS driver_pay,
       sum(base_fare_sum) - sum(driver_pay_sum)                AS platform_take,
       1 - sum(driver_pay_sum) / nullif(sum(base_fare_sum), 0) AS take_rate,
       sum(tips_sum)                                           AS tips_to_drivers
FROM gold.v_zone_hour
WHERE company IN ('Uber', 'Lyft')
GROUP BY ALL;

-- Mart registry: one row per spoke. It records which department owns which schema, the Snowflake role that
-- is granted it (sql/91_snowflake_setup.sql) and whether that role may see driver pay. Every department reads
-- the SAME gold star (same facts, same conformed dimensions, same definitions) through its OWN schema.
-- Adding a department = one new schema of views above + one row here; the hub is not touched.
CREATE OR REPLACE TABLE control.mart_registry AS
SELECT * FROM (VALUES
    ('Pricing',           'mart_pricing',          'PRICING_ANALYST',  'v_take_rate',         true,
     'Take rate and negative-take share, wet vs dry'),
    ('Driver Operations', 'mart_driver_ops',       'DRIVER_OPS',       'v_driver_pay',        true,
     'Driver pay per trip-minute and share of trips below the TLC floor'),
    ('Rider Experience',  'mart_rider_experience', 'RIDER_EXPERIENCE', 'v_waits',             false,
     'Request-to-arrival wait; no fare or pay columns'),
    ('Finance',           'mart_finance',          'FINANCE_ANALYST',  'v_monthly_economics', true,
     'Monthly platform take, driver pay and tips')
) AS t(department, schema_name, snowflake_role, main_view, sees_driver_pay, purpose);
