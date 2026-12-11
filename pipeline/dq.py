"""Data-quality tests, named after dbt's test types. Each test is a query that counts failing rows; 0 = pass.

Severity: error = the warehouse is wrong and must be fixed before use; warn = report it, data still usable.
"""
from datetime import datetime

from . import config

DIMS = {
    "dim_date": "date_key", "dim_hour": "hour_key", "dim_zone": "zone_key", "dim_service": "service_key",
    "dim_rate_code": "rate_code_key", "dim_payment_type": "payment_type_key",
    "dim_weather_hour": "weather_hour_key", "dim_pay_rule": "pay_rule_key",
}

FACT_TRIP_FKS = [
    ("date_key", "dim_date", "date_key"), ("hour_key", "dim_hour", "hour_key"),
    ("pu_zone_key", "dim_zone", "zone_key"), ("do_zone_key", "dim_zone", "zone_key"),
    ("service_key", "dim_service", "service_key"), ("rate_code_key", "dim_rate_code", "rate_code_key"),
    ("payment_type_key", "dim_payment_type", "payment_type_key"),
    ("weather_hour_key", "dim_weather_hour", "weather_hour_key"), ("pay_rule_key", "dim_pay_rule", "pay_rule_key"),
]


def _tests():
    tests = []

    def add(name, kind, severity, sql, why):
        tests.append((name, kind, severity, sql, why))

    for dim, key in DIMS.items():
        add(f"{dim}.{key}", "unique", "error",
            f"SELECT count(*) - count(DISTINCT {key}) FROM gold.{dim}", "one row per member")
    for dim, key in DIMS.items():
        if dim not in ("dim_date", "dim_hour"):
            add(f"{dim} has unknown member", "not_null", "error",
                f"SELECT CASE WHEN count(*) FILTER (WHERE {key} = 0) = 1 THEN 0 ELSE 1 END FROM gold.{dim}",
                "key 0 exists so no fact row is lost to a failed lookup")
    add("fact_zone_hour grain", "unique", "error",
        """SELECT count(*) FROM (SELECT 1 FROM gold.fact_zone_hour
           GROUP BY date_key, hour_key, pu_zone_key, service_key HAVING count(*) > 1)""",
        "one row per service x pickup zone x local hour")
    add("silver.weather_hour.hour_local", "unique", "error",
        "SELECT count(*) - count(DISTINCT hour_local) FROM silver.weather_hour", "one row per local hour")

    key_nulls = " OR ".join(f"{c} IS NULL" for c, _, _ in FACT_TRIP_FKS)
    add("fact_trip foreign keys", "not_null", "error",
        f"SELECT count(*) FROM gold.fact_trip WHERE {key_nulls}", "every trip points at every dimension")
    add("silver kept trips have pickup time and service", "not_null", "error",
        "SELECT count(*) FROM silver.trips WHERE exclude_reason IS NULL AND (pickup_ts IS NULL OR service_code IS NULL)",
        "date and service are mandatory for analysis")
    add("Uber/Lyft trips have fare and driver pay", "not_null", "warn",
        """SELECT count(*) FROM gold.fact_trip
           WHERE service_key IN (1, 2) AND (base_fare IS NULL OR driver_pay IS NULL)""",
        "take rate needs both")

    add("silver.trips.exclude_reason", "accepted_values", "error",
        """SELECT count(*) FROM silver.trips WHERE exclude_reason NOT IN
           ('pickup_outside_file_month', 'dropoff_before_pickup', 'duration_over_6h', 'negative_amount', 'duplicate')""",
        "only documented exclusion reasons")
    add("silver.trips.service_code", "accepted_values", "error",
        "SELECT count(*) FROM silver.trips WHERE service_code NOT IN ('HV0003', 'HV0005', 'YELLOW', 'GREEN', 'FHV')",
        "Juno/Via or a new licensee would appear here")
    add("dim_weather_hour.rain_band", "accepted_values", "error",
        """SELECT count(*) FROM gold.dim_weather_hour
           WHERE rain_band NOT IN ('dry', 'light', 'moderate', 'heavy', 'not observed')""", "NWS bands only")
    add("control.load_control.status", "accepted_values", "error",
        "SELECT count(*) FROM control.load_control WHERE status NOT IN ('loaded', 'quarantined', 'not_published', 'failed')",
        "load states are a closed list")

    for col, dim, key in FACT_TRIP_FKS:
        add(f"fact_trip.{col} -> {dim}", "relationships", "error",
            f"""SELECT count(*) FROM gold.fact_trip f
                WHERE NOT EXISTS (SELECT 1 FROM gold.{dim} d WHERE d.{key} = f.{col})""",
            "no orphan fact rows")
    for col, dim, key in [("service_key", "dim_service", "service_key"), ("pu_zone_key", "dim_zone", "zone_key"),
                          ("weather_hour_key", "dim_weather_hour", "weather_hour_key")]:
        add(f"fact_zone_hour.{col} -> {dim}", "relationships", "error",
            f"""SELECT count(*) FROM gold.fact_zone_hour f
                WHERE NOT EXISTS (SELECT 1 FROM gold.{dim} d WHERE d.{key} = f.{col})""",
            "no orphan aggregate rows")

    add("bronze -> silver reconciles", "reconciliation", "error",
        "SELECT count(*) FROM control.reconciliation_silver WHERE NOT coalesce(source_equals_silver, false)",
        "source rows = silver rows for every month")
    add("silver -> gold reconciles", "reconciliation", "error",
        "SELECT count(*) FROM control.reconciliation_gold WHERE NOT coalesce(balanced, false)",
        "kept rows = fact_trip rows = zone-hour trips")
    add("fact_zone_hour totals = fact_trip totals", "reconciliation", "error",
        """SELECT CAST(abs(a.trips - b.trips) + (abs(a.fare - b.fare) > 1)::INT + (abs(a.pay - b.pay) > 1)::INT AS BIGINT)
           FROM (SELECT count(*) AS trips, coalesce(sum(base_fare), 0) AS fare, coalesce(sum(driver_pay), 0) AS pay
                 FROM gold.fact_trip) a,
                (SELECT sum(trip_count) AS trips, coalesce(sum(base_fare_sum), 0) AS fare,
                        coalesce(sum(driver_pay_sum), 0) AS pay FROM gold.fact_zone_hour) b""",
        "the aggregate fact adds up to the atomic fact: same trips, fares and pay")
    for schema, view, col in [("mart_pricing", "v_take_rate", "trips"), ("mart_driver_ops", "v_driver_pay", "trips"),
                              ("mart_finance", "v_monthly_economics", "trips")]:
        add(f"{schema} reconciles to gold", "reconciliation", "error",
            f"""SELECT CAST(abs((SELECT sum({col}) FROM {schema}.{view})
                       - (SELECT sum(trip_count) FROM gold.fact_zone_hour WHERE service_key IN (1, 2))) AS BIGINT)""",
            "each department sees exactly the Uber and Lyft trips in gold")
    add("mart_rider_experience reconciles to gold", "reconciliation", "error",
        """SELECT CAST(abs((SELECT sum(trips_with_wait) FROM mart_rider_experience.v_waits)
                   - (SELECT sum(wait_to_arrival_count) FROM gold.fact_zone_hour WHERE service_key IN (1, 2))) AS BIGINT)""",
        "the waits mart uses the same wait measure as gold")
    add("weather covers every hour of the window", "reconciliation", "error",
        """SELECT 2928 - count(*) FROM gold.dim_weather_hour
           WHERE hour_local >= TIMESTAMP '2026-06-01' AND hour_local < TIMESTAMP '2026-10-01'""",
        "122 days x 24 hours")

    add("dim_pay_rule versions do not overlap", "business_rule", "error",
        """SELECT count(*) FROM gold.dim_pay_rule a JOIN gold.dim_pay_rule b
           ON a.vehicle_class = b.vehicle_class AND a.area = b.area AND a.pay_rule_key < b.pay_rule_key
          AND a.pay_rule_key > 0 AND a.valid_from <= b.valid_to AND b.valid_from <= a.valid_to""",
        "Type 2: exactly one rate in force on any date")
    add("take rate between 0 and 50% per company-month", "business_rule", "warn",
        """SELECT count(*) FROM (
             SELECT service_key, source_period, 1 - sum(driver_pay) / sum(base_fare) AS take
             FROM gold.fact_trip WHERE service_key IN (1, 2) GROUP BY ALL)
           WHERE take NOT BETWEEN 0 AND 0.5""",
        "outside this range means a mapping error")
    add("trip in a wait outlier has no wait measure", "business_rule", "error",
        """SELECT count(*) FROM gold.fact_trip WHERE wait_to_arrival_sec < 0 OR wait_to_arrival_sec > 3600""",
        "outliers are excluded from wait averages")
    add("every department mart is registered", "business_rule", "error",
        """SELECT count(*) FROM information_schema.schemata
           WHERE schema_name LIKE 'mart_%' AND schema_name NOT IN (SELECT schema_name FROM control.mart_registry)""",
        "each spoke has a named department, role and owner")
    add("Rider Experience mart has no fare or pay columns", "business_rule", "error",
        """SELECT count(*) FROM information_schema.columns
           WHERE table_schema = 'mart_rider_experience'
             AND (column_name ILIKE '%pay%' OR column_name ILIKE '%fare%' OR column_name ILIKE '%take%')""",
        "commercially sensitive columns stay out of a team that does not need them")
    add("every expected TLC month loaded", "freshness", "warn",
        f"""SELECT {len(config.WINDOW) * len(config.TRIP_SOURCES)} - count(*) FROM control.load_control
            WHERE role = 'window' AND status = 'loaded' AND source IN ('green', 'yellow', 'fhv', 'fhvhv')""",
        "FHV Sep 2026 not yet published by TLC")
    return tests


def run(con):
    results = []
    for name, kind, severity, sql, why in _tests():
        failures = con.execute(sql).fetchone()[0] or 0
        status = "pass" if failures == 0 else ("FAIL" if severity == "error" else "WARN")
        results.append((name, kind, severity, int(failures), status, why))
    return results


def write_report(results, path):
    checked = datetime.now().strftime("%Y-%m-%d %H:%M")
    counts = {s: sum(1 for r in results if r[4] == s) for s in ("pass", "WARN", "FAIL")}
    lines = [
        "# Data-quality test report",
        "",
        f"Generated by `python3 run.py test` on {checked}. Each test counts failing rows; 0 = pass.",
        f"**{counts['pass']} passed, {counts['WARN']} warnings, {counts['FAIL']} failures** "
        f"out of {len(results)} tests.",
        "",
        "Test types follow dbt's names (unique, not_null, accepted_values, relationships) without adopting dbt;",
        "reconciliation, business-rule and freshness tests are added for this warehouse.",
        "",
        "| Test | Type | Severity | Failing rows | Result | Why it matters |",
        "|---|---|---|---|---|---|",
    ]
    for name, kind, severity, failures, status, why in results:
        lines.append(f"| {name} | {kind} | {severity} | {failures:,} | {status} | {why} |")
    path.write_text("\n".join(lines) + "\n")
