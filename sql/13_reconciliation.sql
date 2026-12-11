-- Every source row accounted for: rows in the file = rows in silver = rows kept + rows excluded (by reason).
CREATE OR REPLACE VIEW control.reconciliation_silver AS
WITH silver AS (
    SELECT source, source_period AS period,
           count(*) AS silver_rows,
           count(*) FILTER (WHERE exclude_reason IS NULL) AS kept_rows,
           count(*) FILTER (WHERE exclude_reason = 'pickup_outside_file_month') AS excl_outside_month,
           count(*) FILTER (WHERE exclude_reason = 'dropoff_before_pickup') AS excl_dropoff_before_pickup,
           count(*) FILTER (WHERE exclude_reason = 'duration_over_6h') AS excl_over_6h,
           count(*) FILTER (WHERE exclude_reason = 'negative_amount') AS excl_negative_amount,
           count(*) FILTER (WHERE exclude_reason = 'duplicate') AS excl_duplicate
    FROM silver.trips
    GROUP BY ALL
)
SELECT c.source, c.period,
       c.row_count AS source_rows,
       s.silver_rows,
       s.kept_rows,
       s.silver_rows - s.kept_rows AS excluded_rows,
       s.excl_outside_month, s.excl_dropoff_before_pickup, s.excl_over_6h, s.excl_negative_amount, s.excl_duplicate,
       c.row_count = s.silver_rows AS source_equals_silver
FROM control.load_control c
LEFT JOIN silver s USING (source, period)
WHERE c.role = 'window' AND c.status = 'loaded' AND c.source IN ('green', 'yellow', 'fhv', 'fhvhv');
