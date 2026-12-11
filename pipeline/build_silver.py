import hashlib
from datetime import datetime

from . import config, db

# Conformed silver columns and their types, in table order.
TARGET = [
    ("service_code", "VARCHAR"), ("dispatching_base_num", "VARCHAR"), ("request_source", "VARCHAR"),
    ("pickup_ts", "TIMESTAMP"), ("dropoff_ts", "TIMESTAMP"), ("request_ts", "TIMESTAMP"), ("on_scene_ts", "TIMESTAMP"),
    ("pu_zone_id", "INTEGER"), ("do_zone_id", "INTEGER"), ("trip_miles", "DOUBLE"), ("trip_minutes", "DOUBLE"),
    ("base_fare", "DOUBLE"), ("driver_pay", "DOUBLE"), ("tips", "DOUBLE"), ("tolls", "DOUBLE"),
    ("cbd_congestion_fee", "DOUBLE"), ("congestion_surcharge", "DOUBLE"), ("airport_fee", "DOUBLE"),
    ("total_amount", "DOUBLE"), ("rate_code_id", "INTEGER"), ("payment_type_id", "INTEGER"),
    ("passenger_count", "INTEGER"), ("is_wav", "BOOLEAN"), ("is_shared", "BOOLEAN"),
]

# Source-to-target mapping: target column -> (SQL expression, source columns it needs).
# A target with no entry, or whose source columns are absent from that file, is loaded as NULL.
MAPPING = {
    "fhvhv": {
        "service_code": ("hvfhs_license_num", ["hvfhs_license_num"]),
        "dispatching_base_num": ("dispatching_base_num", ["dispatching_base_num"]),
        "pickup_ts": ("pickup_datetime", ["pickup_datetime"]),
        "dropoff_ts": ("dropoff_datetime", ["dropoff_datetime"]),
        "request_ts": ("request_datetime", ["request_datetime"]),
        "on_scene_ts": ("on_scene_datetime", ["on_scene_datetime"]),
        "pu_zone_id": ("PULocationID", ["PULocationID"]),
        "do_zone_id": ("DOLocationID", ["DOLocationID"]),
        "trip_miles": ("trip_miles", ["trip_miles"]),
        "trip_minutes": ("trip_time / 60.0", ["trip_time"]),
        "base_fare": ("base_passenger_fare", ["base_passenger_fare"]),
        "driver_pay": ("driver_pay", ["driver_pay"]),
        "tips": ("tips", ["tips"]),
        "tolls": ("tolls", ["tolls"]),
        "cbd_congestion_fee": ("cbd_congestion_fee", ["cbd_congestion_fee"]),
        "congestion_surcharge": ("congestion_surcharge", ["congestion_surcharge"]),
        "airport_fee": ("airport_fee", ["airport_fee"]),
        "is_wav": ("wav_match_flag = 'Y'", ["wav_match_flag"]),
        "is_shared": ("shared_match_flag = 'Y'", ["shared_match_flag"]),
    },
    "yellow": {
        "service_code": ("'YELLOW'", []),
        "request_source": ("request_source", ["request_source"]),
        "pickup_ts": ("tpep_pickup_datetime", ["tpep_pickup_datetime"]),
        "dropoff_ts": ("tpep_dropoff_datetime", ["tpep_dropoff_datetime"]),
        "pu_zone_id": ("PULocationID", ["PULocationID"]),
        "do_zone_id": ("DOLocationID", ["DOLocationID"]),
        "trip_miles": ("trip_distance", ["trip_distance"]),
        "trip_minutes": ("date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) / 60.0",
                         ["tpep_pickup_datetime", "tpep_dropoff_datetime"]),
        "base_fare": ("fare_amount", ["fare_amount"]),
        "tips": ("tip_amount", ["tip_amount"]),
        "tolls": ("tolls_amount", ["tolls_amount"]),
        "cbd_congestion_fee": ("cbd_congestion_fee", ["cbd_congestion_fee"]),
        "congestion_surcharge": ("congestion_surcharge", ["congestion_surcharge"]),
        "airport_fee": ("Airport_fee", ["Airport_fee"]),
        "total_amount": ("total_amount", ["total_amount"]),
        "rate_code_id": ("RatecodeID", ["RatecodeID"]),
        "payment_type_id": ("payment_type", ["payment_type"]),
        "passenger_count": ("passenger_count", ["passenger_count"]),
    },
    "green": {
        "service_code": ("'GREEN'", []),
        "request_source": ("request_source", ["request_source"]),
        "pickup_ts": ("lpep_pickup_datetime", ["lpep_pickup_datetime"]),
        "dropoff_ts": ("lpep_dropoff_datetime", ["lpep_dropoff_datetime"]),
        "pu_zone_id": ("PULocationID", ["PULocationID"]),
        "do_zone_id": ("DOLocationID", ["DOLocationID"]),
        "trip_miles": ("trip_distance", ["trip_distance"]),
        "trip_minutes": ("date_diff('second', lpep_pickup_datetime, lpep_dropoff_datetime) / 60.0",
                         ["lpep_pickup_datetime", "lpep_dropoff_datetime"]),
        "base_fare": ("fare_amount", ["fare_amount"]),
        "tips": ("tip_amount", ["tip_amount"]),
        "tolls": ("tolls_amount", ["tolls_amount"]),
        "cbd_congestion_fee": ("cbd_congestion_fee", ["cbd_congestion_fee"]),
        "congestion_surcharge": ("congestion_surcharge", ["congestion_surcharge"]),
        "total_amount": ("total_amount", ["total_amount"]),
        "rate_code_id": ("RatecodeID", ["RatecodeID"]),
        "payment_type_id": ("payment_type", ["payment_type"]),
        "passenger_count": ("passenger_count", ["passenger_count"]),
    },
    "fhv": {
        "service_code": ("'FHV'", []),
        "dispatching_base_num": ("dispatching_base_num", ["dispatching_base_num"]),
        "pickup_ts": ("pickup_datetime", ["pickup_datetime"]),
        "dropoff_ts": ("dropOff_datetime", ["dropOff_datetime"]),
        "pu_zone_id": ("PUlocationID", ["PUlocationID"]),
        "do_zone_id": ("DOlocationID", ["DOlocationID"]),
        "trip_minutes": ("date_diff('second', pickup_datetime, dropOff_datetime) / 60.0",
                         ["pickup_datetime", "dropOff_datetime"]),
    },
}


def _file_columns(con, source, period):
    rows = con.execute(
        "SELECT lower(column_name) FROM control.schema_inventory WHERE source = ? AND period = ?",
        [source, period],
    ).fetchall()
    return {r[0] for r in rows}


def conformed_select(con, source, period, path):
    present = _file_columns(con, source, period)
    exprs = []
    for col, typ in TARGET:
        expr, needs = MAPPING[source].get(col, (None, []))
        if expr is None or any(n.lower() not in present for n in needs):
            exprs.append(f"NULL::{typ} AS {col}")
        else:
            exprs.append(f"({expr})::{typ} AS {col}")
    quoted = "'" + str(path).replace("'", "''") + "'"
    return "SELECT " + ",\n           ".join(exprs) + f"\n    FROM read_parquet({quoted})"


def rules_fingerprint():
    text = (config.SQL_DIR / "11_silver_trips.sql").read_text() + repr(TARGET) + repr(MAPPING)
    return hashlib.sha256(text.encode()).hexdigest()


def _pending(con, rules_sha):
    """Loaded window files whose silver month is missing, was built from a different file version,
    or was built with different cleaning rules."""
    return con.execute(
        """SELECT c.source, c.period, c.local_path, c.sha256, c.row_count
           FROM control.load_control c
           LEFT JOIN control.silver_build b USING (source, period)
           WHERE c.role = 'window' AND c.status = 'loaded'
             AND c.source IN ('green', 'yellow', 'fhv', 'fhvhv')
             AND (b.bronze_sha256 IS NULL OR b.bronze_sha256 <> c.sha256
                  OR b.rules_sha256 IS DISTINCT FROM ?)
           ORDER BY c.period, c.source""",
        [rules_sha],
    ).fetchall()


def build_trips(con, force=False):
    if force:
        con.execute("DELETE FROM control.silver_build")
    rules_sha = rules_fingerprint()
    pending = _pending(con, rules_sha)
    if not pending:
        print("  silver trips: every month is current, nothing to rebuild")
    template = (config.SQL_DIR / "11_silver_trips.sql").read_text()
    for source, period, path, sha, rows_in in pending:
        started = datetime.now()
        sql = template.format(source=source, period=period, conformed=conformed_select(con, source, period, path))
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute("DELETE FROM silver.trips WHERE source = ? AND source_period = ?", [source, period])
            con.execute(sql)
            excluded = con.execute(
                """SELECT count(*) FROM silver.trips
                   WHERE source = ? AND source_period = ? AND exclude_reason IS NOT NULL""",
                [source, period],
            ).fetchone()[0]
            con.execute(
                """INSERT OR REPLACE INTO control.silver_build
                   (source, period, bronze_sha256, rows_in, rows_excluded, built_at, rules_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [source, period, sha, rows_in, excluded, datetime.now(), rules_sha],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        secs = (datetime.now() - started).total_seconds()
        print(f"  silver {source} {period}: {rows_in:,} rows, {excluded:,} excluded ({secs:.0f}s)")


def build_weather(con):
    before = con.execute("SELECT count(*) FROM silver.weather_hour").fetchone()[0]
    db.run_sql_file(con, "12_silver_weather.sql")
    after = con.execute("SELECT count(*), max(hour_local) FROM silver.weather_hour").fetchone()
    print(f"  silver weather: {after[0]:,} local hours ({after[0] - before:,} new), latest {after[1]}")
