from datetime import datetime

from . import config, db


def build_dims(con):
    db.run_sql_file(con, "21_gold_dims.sql")
    for table in ["dim_date", "dim_hour", "dim_zone", "dim_service", "dim_rate_code",
                  "dim_payment_type", "dim_weather_hour", "dim_pay_rule"]:
        n = con.execute(f"SELECT count(*) FROM gold.{table}").fetchone()[0]
        print(f"  gold {table}: {n:,} rows")


def _pending(con):
    """Silver months that gold has not seen, or that silver rebuilt after gold was built."""
    return con.execute(
        """SELECT s.source, s.period, s.built_at
           FROM control.silver_build s
           LEFT JOIN control.gold_build g USING (source, period)
           WHERE g.silver_built_at IS NULL OR g.silver_built_at <> s.built_at
           ORDER BY s.period, s.source"""
    ).fetchall()


def build_facts(con, force=False):
    if force:
        con.execute("DELETE FROM control.gold_build")
    pending = _pending(con)
    if not pending:
        print("  gold facts: every month is current, nothing to rebuild")
    fact_sql = (config.SQL_DIR / "22_gold_fact_trip.sql").read_text()
    agg_sql = (config.SQL_DIR / "23_gold_fact_zone_hour.sql").read_text()
    for source, period, silver_built_at in pending:
        started = datetime.now()
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                """DELETE FROM gold.fact_zone_hour WHERE service_key IN
                       (SELECT service_key FROM gold.dim_service WHERE source = ?)
                   AND date_key // 100 = ?""",
                [source, int(period.replace("-", ""))],
            )
            con.execute(
                """DELETE FROM gold.fact_trip WHERE source_period = ? AND service_key IN
                       (SELECT service_key FROM gold.dim_service WHERE source = ?)""",
                [period, source],
            )
            con.execute(fact_sql.format(source=source, period=period))
            con.execute(agg_sql.format(source=source, period=period))
            rows = con.execute(
                """SELECT count(*) FROM gold.fact_trip f JOIN gold.dim_service s USING (service_key)
                   WHERE f.source_period = ? AND s.source = ?""",
                [period, source],
            ).fetchone()[0]
            con.execute(
                """INSERT OR REPLACE INTO control.gold_build (source, period, silver_built_at, fact_rows, built_at)
                   VALUES (?, ?, ?, ?, ?)""",
                [source, period, silver_built_at, rows, datetime.now()],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        secs = (datetime.now() - started).total_seconds()
        print(f"  gold {source} {period}: {rows:,} fact_trip rows ({secs:.0f}s)")
