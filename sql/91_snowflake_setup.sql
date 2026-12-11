-- Production platform setup: Snowflake compute and governance over Apache Iceberg tables on S3.
-- This is the D4 design written as code. It is NOT run by the local DuckDB build (run.py); it is what an
-- administrator would run once to stand the same warehouse up for Lyft. Layers, table names, the two facts,
-- the conformed dimensions and the department marts are identical to the local build.

-- 1. Compute: loading and querying are separated so a monthly load never slows an analyst.
CREATE WAREHOUSE IF NOT EXISTS LOAD_WH     WAREHOUSE_SIZE = 'SMALL'  AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE;
CREATE WAREHOUSE IF NOT EXISTS ANALYST_WH  WAREHOUSE_SIZE = 'XSMALL' AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE;
CREATE RESOURCE MONITOR IF NOT EXISTS ANALYST_MONTHLY WITH CREDIT_QUOTA = 100 FREQUENCY = MONTHLY
    START_TIMESTAMP = IMMEDIATELY TRIGGERS ON 90 PERCENT DO NOTIFY ON 100 PERCENT DO SUSPEND;
ALTER WAREHOUSE ANALYST_WH SET RESOURCE_MONITOR = ANALYST_MONTHLY;

-- 2. Storage: one open copy of the data in S3, in Iceberg tables that Snowflake, Spark and Python can all read.
CREATE EXTERNAL VOLUME IF NOT EXISTS RIDESHARE_LAKE STORAGE_LOCATIONS = ((
    NAME = 'us-east-1' STORAGE_PROVIDER = 'S3'
    STORAGE_BASE_URL = 's3://lyft-nyc-marketplace-lake/'           -- raw files land under s3://.../landing/
    STORAGE_AWS_ROLE_ARN = 'arn:aws:iam::<account-id>:role/snowflake-rideshare-lake'));

CREATE DATABASE IF NOT EXISTS RIDESHARE;
CREATE SCHEMA IF NOT EXISTS RIDESHARE.STAGE;    -- bronze: files as delivered
CREATE SCHEMA IF NOT EXISTS RIDESHARE.NDS;      -- silver: conformed trips and hourly weather
CREATE SCHEMA IF NOT EXISTS RIDESHARE.DDS;      -- gold: the star schema (the hub)
CREATE SCHEMA IF NOT EXISTS RIDESHARE.CONTROL;  -- load control, load log, contracts, build fingerprints, mart registry
CREATE SCHEMA IF NOT EXISTS RIDESHARE.MART_PRICING;           -- the spokes: one schema per department
CREATE SCHEMA IF NOT EXISTS RIDESHARE.MART_DRIVER_OPS;
CREATE SCHEMA IF NOT EXISTS RIDESHARE.MART_RIDER_EXPERIENCE;
CREATE SCHEMA IF NOT EXISTS RIDESHARE.MART_FINANCE;

-- The two fact tables, as Iceberg tables clustered by date so a month filter skips most files.
-- (Full column lists are in sql/20_gold_tables.sql; two are shown in full here.)
CREATE ICEBERG TABLE IF NOT EXISTS RIDESHARE.DDS.FACT_ZONE_HOUR (
    date_key INT, hour_key INT, pu_zone_key INT, service_key INT, weather_hour_key BIGINT,
    trip_count BIGINT, trip_miles_sum DOUBLE, trip_minutes_sum DOUBLE,
    base_fare_sum DOUBLE, base_fare_count BIGINT, driver_pay_sum DOUBLE, driver_pay_count BIGINT,
    tips_sum DOUBLE, wait_to_arrival_sec_sum DOUBLE, wait_to_arrival_count BIGINT,
    negative_take_count BIGINT, min_pay_floor_sum DOUBLE, below_floor_count BIGINT, floor_trip_count BIGINT)
    CATALOG = 'SNOWFLAKE' EXTERNAL_VOLUME = 'RIDESHARE_LAKE' BASE_LOCATION = 'dds/fact_zone_hour/'
    CLUSTER BY (date_key);
-- RIDESHARE.DDS.FACT_TRIP is created the same way with BASE_LOCATION = 'dds/fact_trip/' and CLUSTER BY (date_key).

-- 3. Security: least privilege. Each department's role sees gold read-only and its own mart.
CREATE ROLE IF NOT EXISTS LOADER;            -- pipeline service account: writes every layer
CREATE ROLE IF NOT EXISTS ENGINEER;          -- data custodian: reads everything, changes through code review
CREATE ROLE IF NOT EXISTS PRICING_ANALYST;
CREATE ROLE IF NOT EXISTS DRIVER_OPS;
CREATE ROLE IF NOT EXISTS RIDER_EXPERIENCE;
CREATE ROLE IF NOT EXISTS FINANCE_ANALYST;
CREATE ROLE IF NOT EXISTS VIEWER;            -- leadership and the dashboard

GRANT USAGE ON WAREHOUSE LOAD_WH    TO ROLE LOADER;
GRANT USAGE ON WAREHOUSE ANALYST_WH TO ROLE ENGINEER;
GRANT USAGE ON WAREHOUSE ANALYST_WH TO ROLE PRICING_ANALYST;
GRANT USAGE ON WAREHOUSE ANALYST_WH TO ROLE DRIVER_OPS;
GRANT USAGE ON WAREHOUSE ANALYST_WH TO ROLE RIDER_EXPERIENCE;
GRANT USAGE ON WAREHOUSE ANALYST_WH TO ROLE FINANCE_ANALYST;
GRANT USAGE ON WAREHOUSE ANALYST_WH TO ROLE VIEWER;
GRANT ALL ON DATABASE RIDESHARE TO ROLE LOADER;

-- Raw and staged layers hold PII-adjacent fields (base licence numbers, exact timestamps): loader and engineer only.
GRANT USAGE ON SCHEMA RIDESHARE.STAGE TO ROLE ENGINEER;
GRANT USAGE ON SCHEMA RIDESHARE.NDS   TO ROLE ENGINEER;

-- Same hub for every department: gold is readable by all analyst roles.
GRANT USAGE ON DATABASE RIDESHARE TO ROLE PRICING_ANALYST;
GRANT USAGE ON SCHEMA RIDESHARE.DDS TO ROLE PRICING_ANALYST;
GRANT SELECT ON ALL TABLES IN SCHEMA RIDESHARE.DDS TO ROLE PRICING_ANALYST;
-- (repeat the three grants above for DRIVER_OPS, RIDER_EXPERIENCE, FINANCE_ANALYST and ENGINEER)

-- Different spoke for each department: a role can use only its own mart schema.
GRANT USAGE ON SCHEMA RIDESHARE.MART_PRICING          TO ROLE PRICING_ANALYST;
GRANT USAGE ON SCHEMA RIDESHARE.MART_DRIVER_OPS       TO ROLE DRIVER_OPS;
GRANT USAGE ON SCHEMA RIDESHARE.MART_RIDER_EXPERIENCE TO ROLE RIDER_EXPERIENCE;
GRANT USAGE ON SCHEMA RIDESHARE.MART_FINANCE          TO ROLE FINANCE_ANALYST;
GRANT SELECT ON FUTURE VIEWS IN SCHEMA RIDESHARE.MART_PRICING          TO ROLE PRICING_ANALYST;
GRANT SELECT ON FUTURE VIEWS IN SCHEMA RIDESHARE.MART_DRIVER_OPS       TO ROLE DRIVER_OPS;
GRANT SELECT ON FUTURE VIEWS IN SCHEMA RIDESHARE.MART_RIDER_EXPERIENCE TO ROLE RIDER_EXPERIENCE;
GRANT SELECT ON FUTURE VIEWS IN SCHEMA RIDESHARE.MART_FINANCE          TO ROLE FINANCE_ANALYST;

-- Driver pay is commercially sensitive: masked in gold for roles whose control.mart_registry row says sees_driver_pay = false.
CREATE MASKING POLICY IF NOT EXISTS RIDESHARE.CONTROL.MASK_DRIVER_PAY AS (val DOUBLE) RETURNS DOUBLE ->
    CASE WHEN IS_ROLE_IN_SESSION('PRICING_ANALYST') OR IS_ROLE_IN_SESSION('DRIVER_OPS')
           OR IS_ROLE_IN_SESSION('FINANCE_ANALYST') OR IS_ROLE_IN_SESSION('ENGINEER') OR IS_ROLE_IN_SESSION('LOADER')
         THEN val ELSE NULL END;
ALTER ICEBERG TABLE RIDESHARE.DDS.FACT_ZONE_HOUR MODIFY COLUMN driver_pay_sum SET MASKING POLICY RIDESHARE.CONTROL.MASK_DRIVER_PAY;

-- 4. Orchestration: a weekly check that runs the same steps as `python3 run.py refresh`
-- (reference -> load -> silver -> gold -> test -> export), each step safe to repeat.
CREATE TASK IF NOT EXISTS RIDESHARE.CONTROL.WEEKLY_REFRESH
    WAREHOUSE = LOAD_WH
    SCHEDULE = 'USING CRON 0 6 * * 1 America/New_York'
AS CALL RIDESHARE.CONTROL.REFRESH();   -- stored procedure wrapping the pipeline's SQL files in order
