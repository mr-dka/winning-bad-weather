#!/usr/bin/env python3
"""NYC ride-hail & weather warehouse pipeline.

  python3 run.py check                                  # feasibility: take rate straight from a remote HVFHV file
  python3 run.py init                                   # create schemas and control tables
  python3 run.py reference                              # zone lookup + NOAA weather for the window's year(s)
  python3 run.py load --sources green --periods 2026-06 2026-07
  python3 run.py load                                   # every trip source x every month in the window
  python3 run.py silver                                 # clean trips + hourly weather; rebuilds only changed months
  python3 run.py gold                                   # dimensions (MERGE) + facts for changed months
  python3 run.py test                                   # data-quality tests -> docs/DQ_REPORT.md (read-only)
  python3 run.py profile                                # D2 evidence pack -> docs/D2_EVIDENCE.md + docs/d2/*.png
  python3 run.py docs                                   # source-to-target mapping -> docs/SOURCE_TO_TARGET.md
  python3 run.py diagrams                               # D3 data-flow + star schema -> docs/d3/*.dot (+ .svg/.png)
  python3 run.py analyze                                # D6 example queries -> docs/D6_ANALYSIS.md + docs/d6/*.png
  python3 run.py export                                 # dashboard files -> docs/dashboard/ (hourly, zones, matched)
  python3 run.py refresh                                # new batch end to end: reference, load, silver, gold, test, export
  python3 run.py drift-proof                            # Dec 2024 vs Jan 2025 green files: when cbd_congestion_fee appears
  python3 run.py status                                 # load control, load log, schema drift, contract results
  python3 run.py marts                                  # department marts: who owns which schema, and that each reconciles to gold
"""
import argparse
import sys

from pipeline import build_gold, build_silver, config, db, dq, load_bronze, mapping_doc

CHECK_SQL = """
SELECT hvfhs_license_num,
       count(*)                                                  AS trips,
       round(avg(base_passenger_fare), 2)                        AS avg_fare,
       round(avg(driver_pay), 2)                                 AS avg_driver_pay,
       round(1 - sum(driver_pay) / sum(base_passenger_fare), 3)  AS take_rate,
       round(avg((driver_pay > base_passenger_fare)::INT), 3)    AS negative_take_share
FROM read_parquet('{url}')
GROUP BY 1
ORDER BY trips DESC
"""


def cmd_check(args):
    con = db.connect()
    url = config.trip_url("fhvhv", args.period)
    print(f"Querying {url} (only the needed columns are read)...")
    print(con.sql(CHECK_SQL.format(url=url)))


def cmd_init(args):
    con = db.connect()
    db.init(con)
    load_bronze.refresh_views(con)
    print(f"Initialized {config.DB_PATH}")


def _finish(con, results):
    load_bronze.refresh_views(con)
    bad = [r for r in results if r in ("failed", "quarantined")]
    if bad:
        print(f"\n{len(bad)} file(s) failed or quarantined - see `python3 run.py status`.")
        sys.exit(1)


def cmd_reference(args):
    con = db.connect()
    db.init(con)
    results = [load_bronze.load(con, load_bronze.zone_lookup_file())]
    for year in sorted({p[:4] for p in config.WINDOW}):
        results.append(load_bronze.load(con, load_bronze.weather_file(year)))
    _finish(con, results)


def cmd_load(args):
    con = db.connect()
    db.init(con)
    results = [load_bronze.load(con, load_bronze.trip_file(source, period))
               for period in args.periods for source in args.sources]
    _finish(con, results)


def cmd_silver(args):
    con = db.connect()
    db.init(con)
    load_bronze.refresh_views(con)
    build_silver.build_weather(con)
    build_silver.build_trips(con, force=args.force)
    print("\nRECONCILIATION (source rows -> silver -> kept / excluded by reason)")
    print(con.sql("""SELECT source, period, source_rows, silver_rows, kept_rows, excluded_rows,
                            excl_outside_month AS outside_month, excl_dropoff_before_pickup AS dropoff_first,
                            excl_over_6h AS over_6h, excl_negative_amount AS negative, excl_duplicate AS duplicate,
                            source_equals_silver AS balanced
                     FROM control.reconciliation_silver ORDER BY source, period"""))


def cmd_gold(args):
    con = db.connect()
    db.init(con)
    build_gold.build_dims(con)
    build_gold.build_facts(con, force=args.force)
    print("\nRECONCILIATION (silver kept -> fact_trip -> fact_zone_hour)")
    print(con.sql("SELECT * FROM control.reconciliation_gold ORDER BY source, period"))
    print("LYFT SHARE OF UBER + LYFT TRIPS BY RAIN")
    print(con.sql("SELECT * FROM gold.v_lyft_share_by_rain ORDER BY rain_band_analysis"))
    print("UBER vs LYFT BY RAIN")
    print(con.sql("""SELECT * FROM gold.v_metrics_by_rain WHERE company IN ('Uber', 'Lyft')
                     ORDER BY rain_band_analysis, company"""))


def cmd_test(args):
    con = db.connect(read_only=True)
    results = dq.run(con)
    report = config.ROOT / "docs" / "DQ_REPORT.md"
    dq.write_report(results, report)
    width = max(len(r[0]) for r in results)
    for name, kind, severity, failures, status, _ in results:
        print(f"  {status:<4}  {name:<{width}}  {kind:<15} {failures:>12,}")
    failed = [r for r in results if r[4] == "FAIL"]
    print(f"\n{len(results) - len(failed)} of {len(results)} tests without errors. Report: {report}")
    if failed:
        sys.exit(1)


def cmd_profile(args):
    from pipeline import profile

    con = db.connect(read_only=True)
    print(f"Wrote {profile.build(con)} (charts in docs/d2/)")


def cmd_docs(args):
    path = config.ROOT / "docs" / "SOURCE_TO_TARGET.md"
    mapping_doc.write(path)
    print(f"Wrote {path}")


def cmd_diagrams(args):
    from pipeline import diagrams

    con = db.connect(read_only=True)
    for path in diagrams.build(con):
        print(f"Wrote {path}")


def cmd_analyze(args):
    from pipeline import analyze

    con = db.connect(read_only=True)
    print(f"Wrote {analyze.build(con)} (charts in docs/d6/)")


def cmd_export(args):
    from pipeline import export_dashboard

    con = db.connect(read_only=True)
    for path in export_dashboard.build(con):
        print(f"Wrote {path} ({path.stat().st_size / 1e6:.1f} MB)")


def cmd_refresh(args):
    """One command for a new batch: pick up newly published or restated files, rebuild only what changed, re-test,
    and refresh the dashboard files. The Streamlit dashboard reads the warehouse per query, so it can stay open."""
    steps = [
        ("reference (zones + weather)", cmd_reference, argparse.Namespace()),
        ("load trip files", cmd_load, argparse.Namespace(sources=config.TRIP_SOURCES, periods=config.WINDOW)),
        ("silver", cmd_silver, argparse.Namespace(force=False)),
        ("gold", cmd_gold, argparse.Namespace(force=False)),
        ("data-quality tests", cmd_test, argparse.Namespace()),
        ("dashboard files", cmd_export, argparse.Namespace()),
    ]
    for name, fn, ns in steps:
        print(f"\n=== {name} ===")
        try:
            fn(ns)
        except SystemExit as e:  # load reports failed/quarantined files; tests report errors - say so, keep going
            if e.code:
                print(f"--- {name} reported a problem (see above); continuing with what loaded ---")
    print("\nRefresh done. Press Reload data in the dashboard (or change any filter) to see the new batch.")


def cmd_marts(args):
    """Hub and spokes: every department's mart is its own schema over the same gold star. Shows who owns which
    schema, what each mart holds, and that every mart adds up to the same Uber and Lyft trips as gold."""
    con = db.connect(read_only=True)
    print("Department marts (control.mart_registry):")
    print(con.sql("""SELECT department, schema_name, snowflake_role, main_view, sees_driver_pay
                     FROM control.mart_registry ORDER BY department"""))
    gold_trips = con.execute("SELECT sum(trip_count) FROM gold.fact_zone_hour WHERE service_key IN (1, 2)").fetchone()[0]
    print(f"Gold (hub): {gold_trips:,} Uber + Lyft trips in gold.fact_zone_hour")
    for dept, schema, view in con.execute(
            "SELECT department, schema_name, main_view FROM control.mart_registry ORDER BY department").fetchall():
        cols = [c[0] for c in con.execute(f"DESCRIBE {schema}.{view}").fetchall()]
        trip_col = "trips_with_wait" if "trips_with_wait" in cols else "trips"
        rows, trips = con.execute(f"SELECT count(*), sum({trip_col}) FROM {schema}.{view}").fetchone()
        print(f"  {dept:18s} {schema}.{view}: {rows:,} rows, {trips:,} {trip_col}; columns: {', '.join(cols)}")
    print("Same definition, two departments: take rate from Pricing's mart and from Finance's mart")
    print(con.sql("""SELECT p.company, round(p.take_rate, 4) AS pricing_mart, round(f.take_rate, 4) AS finance_mart
        FROM (SELECT company, 1 - sum(driver_pay) / sum(base_fare) AS take_rate FROM mart_pricing.v_take_rate GROUP BY 1) p
        JOIN (SELECT company, 1 - sum(driver_pay) / sum(gross_base_fare) AS take_rate
              FROM mart_finance.v_monthly_economics GROUP BY 1) f USING (company) ORDER BY 1"""))


def cmd_drift_proof(args):
    con = db.connect()
    db.init(con)
    for source, period in config.DRIFT_FIXTURES:
        load_bronze.load(con, load_bronze.trip_file(source, period, fixture=True))
    print(con.sql("""
        SELECT c.source, c.period, c.role,
               bool_or(lower(s.column_name) = 'cbd_congestion_fee') AS has_cbd_congestion_fee,
               count(s.column_name) AS columns
        FROM control.load_control c
        LEFT JOIN control.schema_inventory s USING (source, period)
        WHERE c.source IN ('green', 'yellow', 'fhvhv', 'fhv') AND c.status = 'loaded'
        GROUP BY ALL ORDER BY c.source, c.period"""))


def cmd_status(args):
    con = db.connect()
    db.init(con)
    print("\nLOAD CONTROL (current state)")
    print(con.sql("""SELECT source, period, status, row_count, content_length // 1000000 AS mb,
                            left(sha256, 12) AS sha256, loaded_at
                     FROM control.load_control ORDER BY source, period"""))
    print("\nLOAD LOG (last 15 attempts)")
    print(con.sql("""SELECT load_id, source, period, action, row_count, message, logged_at
                     FROM control.load_log ORDER BY load_id DESC LIMIT 15"""))
    print("\nSCHEMA DRIFT (columns not present in every loaded file of a source)")
    print(con.sql("""
        WITH files AS (SELECT source, count(DISTINCT period) AS n FROM control.schema_inventory GROUP BY 1)
        SELECT s.source, s.column_name, count(*) AS files_with_column, f.n AS files_total,
               string_agg(s.period, ', ' ORDER BY s.period) AS periods
        FROM control.schema_inventory s JOIN files f USING (source)
        GROUP BY s.source, s.column_name, f.n
        HAVING count(*) < f.n
        ORDER BY 1, 2"""))
    print(f"\nFRESHNESS (TLC publishes about {config.TLC_PUBLICATION_LAG_MONTHS} months after month end)")
    print(con.sql(f"""
        WITH latest AS (
            SELECT source, max(period) AS latest_loaded
            FROM control.load_control
            WHERE role = 'window' AND status = 'loaded' AND source IN ('green', 'yellow', 'fhv', 'fhvhv')
            GROUP BY source)
        SELECT source, latest_loaded,
               strftime(current_date - INTERVAL {config.TLC_PUBLICATION_LAG_MONTHS} MONTH, '%Y-%m') AS expected_by_now,
               CASE WHEN latest_loaded >= strftime(current_date - INTERVAL {config.TLC_PUBLICATION_LAG_MONTHS} MONTH, '%Y-%m')
                    THEN 'fresh' ELSE 'STALE' END AS freshness
        FROM latest ORDER BY source"""))
    print("\nDATA CONTRACT RESULTS (fail = quarantined, warn = new column, info = optional column absent)")
    print(con.sql("""SELECT source, period, severity, issue, string_agg(column_name, ', ' ORDER BY column_name) AS columns
                     FROM control.contract_results GROUP BY ALL ORDER BY source, period, severity"""))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check")
    c.add_argument("--period", default=config.WINDOW[-1])
    c.set_defaults(func=cmd_check)

    sub.add_parser("init").set_defaults(func=cmd_init)
    sub.add_parser("reference").set_defaults(func=cmd_reference)

    l = sub.add_parser("load")
    l.add_argument("--sources", nargs="+", default=config.TRIP_SOURCES, choices=config.TRIP_SOURCES)
    l.add_argument("--periods", nargs="+", default=config.WINDOW)
    l.set_defaults(func=cmd_load)

    s = sub.add_parser("silver")
    s.add_argument("--force", action="store_true", help="rebuild every month, not only changed ones")
    s.set_defaults(func=cmd_silver)

    g = sub.add_parser("gold")
    g.add_argument("--force", action="store_true", help="rebuild every month's facts, not only changed ones")
    g.set_defaults(func=cmd_gold)

    sub.add_parser("test").set_defaults(func=cmd_test)
    sub.add_parser("docs").set_defaults(func=cmd_docs)
    sub.add_parser("profile").set_defaults(func=cmd_profile)
    sub.add_parser("diagrams").set_defaults(func=cmd_diagrams)
    sub.add_parser("analyze").set_defaults(func=cmd_analyze)
    sub.add_parser("export").set_defaults(func=cmd_export)
    sub.add_parser("refresh").set_defaults(func=cmd_refresh)
    sub.add_parser("drift-proof").set_defaults(func=cmd_drift_proof)
    sub.add_parser("status").set_defaults(func=cmd_status)
    sub.add_parser("marts").set_defaults(func=cmd_marts)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
