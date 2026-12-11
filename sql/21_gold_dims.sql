-- Dimensions, each loaded with MERGE so a re-run inserts new members and updates changed ones without
-- duplicating anything. Source columns are listed in table order (DuckDB MERGE maps them by position).

-- dim_date: calendar 2026 plus the unknown member.
MERGE INTO gold.dim_date AS t
USING (
    WITH holidays(d, name) AS (VALUES
        (DATE '2026-01-01', 'New Year''s Day'), (DATE '2026-01-19', 'Martin Luther King Jr. Day'),
        (DATE '2026-02-16', 'Presidents Day'),  (DATE '2026-05-25', 'Memorial Day'),
        (DATE '2026-06-19', 'Juneteenth'),      (DATE '2026-07-03', 'Independence Day (observed)'),
        (DATE '2026-09-07', 'Labor Day'),       (DATE '2026-10-12', 'Columbus Day'),
        (DATE '2026-11-11', 'Veterans Day'),    (DATE '2026-11-26', 'Thanksgiving'),
        (DATE '2026-12-25', 'Christmas Day'))
    SELECT 0, NULL::DATE, NULL, NULL, 'Unknown', NULL, NULL, 'Unknown', NULL, NULL, NULL
    UNION ALL
    SELECT CAST(strftime(r.day, '%Y%m%d') AS INTEGER), r.day::DATE, year(r.day), month(r.day), monthname(r.day),
           day(r.day), isodow(r.day), dayname(r.day), isodow(r.day) >= 6, h.name IS NOT NULL, h.name
    FROM range(DATE '2026-01-01', DATE '2027-01-01', INTERVAL 1 DAY) r(day)
    LEFT JOIN holidays h ON h.d = r.day::DATE
) AS s(date_key, full_date, year, month, month_name, day_of_month, day_of_week, day_name, is_weekend, is_holiday, holiday_name)
ON t.date_key = s.date_key
WHEN MATCHED THEN UPDATE
WHEN NOT MATCHED THEN INSERT;

MERGE INTO gold.dim_hour AS t
USING (
    SELECT h, lpad(h::VARCHAR, 2, '0') || ':00',
           CASE WHEN h < 6 THEN 'Overnight' WHEN h < 10 THEN 'AM peak' WHEN h < 16 THEN 'Midday'
                WHEN h < 20 THEN 'PM peak' ELSE 'Evening' END
    FROM range(24) r(h)
) AS s(hour_key, hour_label, time_band)
ON t.hour_key = s.hour_key
WHEN MATCHED THEN UPDATE
WHEN NOT MATCHED THEN INSERT;

-- dim_zone (Type 1). 265 "Outside of NYC" is a real member: it decides the out-of-town pay rate.
-- is_crz_approx: zones where at least 95% of yellow pickups were charged the CBD congestion fee.
MERGE INTO gold.dim_zone AS t
USING (
    WITH crz AS (
        SELECT pu_zone_id, avg(CASE WHEN cbd_congestion_fee > 0 THEN 1.0 ELSE 0 END) >= 0.95 AS is_crz
        FROM silver.trips
        WHERE source = 'yellow' AND exclude_reason IS NULL AND cbd_congestion_fee IS NOT NULL
        GROUP BY 1 HAVING count(*) >= 500
    )
    SELECT 0, NULL, 'Unknown', 'Zone not in lookup', 'Unknown', false, false, now()
    UNION ALL
    SELECT z.LocationID, z.LocationID, z.Borough, z.Zone, z.service_zone,
           z.service_zone IN ('Airports', 'EWR'), coalesce(c.is_crz, false), now()
    FROM bronze.taxi_zone_lookup z
    LEFT JOIN crz c ON c.pu_zone_id = z.LocationID
    WHERE z.LocationID <> 264
) AS s(zone_key, location_id, borough, zone_name, service_zone, is_airport, is_crz_approx, updated_at)
ON t.zone_key = s.zone_key
WHEN MATCHED AND (t.zone_name IS DISTINCT FROM s.zone_name OR t.borough IS DISTINCT FROM s.borough
                  OR t.service_zone IS DISTINCT FROM s.service_zone OR t.is_crz_approx IS DISTINCT FROM s.is_crz_approx)
    THEN UPDATE
WHEN NOT MATCHED THEN INSERT;

-- dim_service (Type 2 on license validity). 1900-01-01 / 9999-12-31 = licensed before / until beyond the warehouse.
MERGE INTO gold.dim_service AS t
USING (VALUES
    (0, 'UNKNOWN', 'Unknown service', 'Unknown', NULL, DATE '1900-01-01', DATE '9999-12-31', true),
    (1, 'HV0003', 'Uber', 'High-volume for-hire', 'fhvhv', DATE '1900-01-01', DATE '9999-12-31', true),
    (2, 'HV0005', 'Lyft', 'High-volume for-hire', 'fhvhv', DATE '1900-01-01', DATE '9999-12-31', true),
    (3, 'YELLOW', 'Yellow taxi', 'Yellow taxi', 'yellow', DATE '1900-01-01', DATE '9999-12-31', true),
    (4, 'GREEN', 'Green taxi', 'Green taxi (street hail livery)', 'green', DATE '1900-01-01', DATE '9999-12-31', true),
    (5, 'FHV', 'Other for-hire bases', 'For-hire (non high-volume)', 'fhv', DATE '1900-01-01', DATE '9999-12-31', true)
) AS s(service_key, service_code, company, industry, source, valid_from, valid_to, is_current)
ON t.service_key = s.service_key
WHEN MATCHED THEN UPDATE
WHEN NOT MATCHED THEN INSERT;

MERGE INTO gold.dim_rate_code AS t
USING (VALUES
    (-1, 'Not applicable - app-dispatched'), (0, 'Unknown (not reported)'),
    (1, 'Standard rate'), (2, 'JFK'), (3, 'Newark'), (4, 'Nassau or Westchester'),
    (5, 'Negotiated fare'), (6, 'Group ride'), (99, 'Null/unknown (reported as 99)')
) AS s(rate_code_key, rate_code_name)
ON t.rate_code_key = s.rate_code_key
WHEN MATCHED THEN UPDATE
WHEN NOT MATCHED THEN INSERT;

-- TLC yellow/green data dictionary (2025): 0 = Flex Fare trip ... 6 = Voided trip.
MERGE INTO gold.dim_payment_type AS t
USING (VALUES
    (-1, NULL, 'Not applicable - app-dispatched', false), (0, NULL, 'Unknown (not reported)', false),
    (1, 0, 'Flex Fare trip', true), (2, 1, 'Credit card', false), (3, 2, 'Cash', false),
    (4, 3, 'No charge', false), (5, 4, 'Dispute', false), (6, 5, 'Unknown (reported as 5)', false),
    (7, 6, 'Voided trip', false)
) AS s(payment_type_key, payment_type_code, payment_type_name, is_app_priced)
ON t.payment_type_key = s.payment_type_key
WHEN MATCHED THEN UPDATE
WHEN NOT MATCHED THEN INSERT;

MERGE INTO gold.dim_weather_hour AS t
USING (
    SELECT 0::BIGINT, NULL::TIMESTAMP, NULL::DOUBLE, 'not observed', 'not observed', NULL::BOOLEAN,
           NULL::DOUBLE, NULL::DOUBLE, NULL::BOOLEAN
    UNION ALL
    SELECT CAST(strftime(hour_local, '%Y%m%d%H') AS BIGINT), hour_local, precip_mm,
           CASE WHEN precip_mm = 0 THEN 'dry' WHEN precip_mm < 2.5 THEN 'light'
                WHEN precip_mm <= 7.6 THEN 'moderate' ELSE 'heavy' END,
           CASE WHEN precip_mm = 0 THEN 'dry' WHEN precip_mm < 2.5 THEN 'light' ELSE 'moderate_or_heavy' END,
           precip_mm > 0, round(temp_c, 1), round(temp_c * 9 / 5 + 32, 1), temp_c >= 32
    FROM silver.weather_hour
) AS s(weather_hour_key, hour_local, precip_mm, rain_band, rain_band_analysis, is_raining, temp_c, temp_f, is_heat)
ON t.weather_hour_key = s.weather_hour_key
WHEN MATCHED AND (t.precip_mm IS DISTINCT FROM s.precip_mm OR t.temp_c IS DISTINCT FROM s.temp_c) THEN UPDATE
WHEN NOT MATCHED THEN INSERT;

-- dim_pay_rule (Type 2): each TLC rate set is a version with valid_from/valid_to; a new rate set closes the
-- previous one. Rates include the utilization rate, as published. Evidence in DESIGN.md section 4.
MERGE INTO gold.dim_pay_rule AS t
USING (VALUES
    (-1, 'Not applicable', 'n/a', 'n/a', NULL, NULL, DATE '1900-01-01', DATE '9999-12-31', true, 'Not an HVFHV trip'),
    (0, 'Unknown', 'unknown', 'unknown', NULL, NULL, DATE '1900-01-01', DATE '9999-12-31', true, 'No rate set covers the trip date'),
    (1, '2025-03 pre-rule', 'non-WAV', 'in-town', 1.361, 0.606, DATE '2025-03-01', DATE '2025-07-31', false,
        'Derived: $0.789 / 58% per mile, $0.351 / 58% per minute'),
    (2, '2025-03 pre-rule', 'WAV', 'in-town', 1.760, 0.606, DATE '2025-03-01', DATE '2025-07-31', false,
        'Derived; WAV per-minute assumed equal to non-WAV, as in Notice 26-03'),
    (3, '2025 rule', 'non-WAV', 'in-town', 1.241, 0.659, DATE '2025-08-01', DATE '2026-02-28', false,
        'Rule adopted 2025-06-25 ($0.850 / 68.5%, $0.351 / 53.3%); effective date as reported'),
    (4, '2025 rule', 'WAV', 'in-town', 1.549, 0.659, DATE '2025-08-01', DATE '2026-02-28', false,
        'Rule adopted 2025-06-25; matches Notice 26-03 / 1.0336'),
    (5, '2026-03 CPI-W update', 'non-WAV', 'in-town', 1.283, 0.681, DATE '2026-03-01', DATE '9999-12-31', true,
        'TLC Industry Notice 26-03'),
    (6, '2026-03 CPI-W update', 'WAV', 'in-town', 1.601, 0.681, DATE '2026-03-01', DATE '9999-12-31', true,
        'TLC Industry Notice 26-03'),
    (7, '2026-03 CPI-W update', 'non-WAV', 'out-of-town', 1.757, 0.725, DATE '2026-03-01', DATE '9999-12-31', true,
        'TLC Industry Notice 26-03'),
    (8, '2026-03 CPI-W update', 'WAV', 'out-of-town', 2.193, 0.725, DATE '2026-03-01', DATE '9999-12-31', true,
        'TLC Industry Notice 26-03')
) AS s(pay_rule_key, rule_version, vehicle_class, area, per_mile, per_minute, valid_from, valid_to, is_current, evidence)
ON t.pay_rule_key = s.pay_rule_key
WHEN MATCHED THEN UPDATE
WHEN NOT MATCHED THEN INSERT;
