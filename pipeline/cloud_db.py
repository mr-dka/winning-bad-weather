"""Build a small warehouse for the hosted dashboard (Streamlit Community Cloud).

The full warehouse (data/warehouse.duckdb, about 9 GB) cannot go on GitHub. The online copy ships
cloud_data/: every gold dimension, gold.fact_zone_hour (2.2M rows, all 104M trips summed),
the control tables, and the schema with its views and department marts, as zstd Parquet.
On first start the app calls ensure(), which loads them into data/warehouse.duckdb in a few seconds.
gold.fact_trip (trip detail) is left empty online; every dashboard view reads fact_zone_hour.

Make cloud_data/ from a built warehouse:  python3 -m pipeline.cloud_db export
"""
import os
import re
import sys
from pathlib import Path

import duckdb

from pipeline import config

CLOUD_DIR = config.ROOT / "cloud_data"


def is_cloud():
    """True when running from the shipped snapshot rather than a locally built warehouse."""
    return (CLOUD_DIR / "schema.sql").exists() and (config.DB_PATH.with_suffix(".cloud")).exists()


def ensure():
    """Create data/warehouse.duckdb from cloud_data/ if the warehouse is missing."""
    if config.DB_PATH.exists() or not (CLOUD_DIR / "schema.sql").exists():
        return
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = config.DB_PATH.with_suffix(".building")
    if tmp.exists():
        tmp.unlink()
    con = duckdb.connect(str(tmp))
    statements = [s.strip() for s in (CLOUD_DIR / "schema.sql").read_text().split(";\n") if s.strip()]
    views = [s for s in statements if s.upper().startswith("CREATE VIEW")]
    for s in statements:
        if s not in views:
            con.execute(s)
    for f in sorted(CLOUD_DIR.glob("*.parquet")):
        schema, table = f.stem.split("__")[0].split("_", 1)  # big tables come in parts: name__1.parquet
        con.execute(f'INSERT INTO "{schema}"."{table}" SELECT * FROM read_parquet(?)', [str(f)])
    pending = views
    while pending:  # views depend on each other; create them in whatever order works
        failed = []
        for s in pending:
            try:
                con.execute(s)
            except duckdb.CatalogException:
                failed.append(s)
        if len(failed) == len(pending):
            raise RuntimeError("Could not create views: " + "; ".join(v[:60] for v in failed))
        pending = failed
    con.execute("CHECKPOINT")
    con.close()
    os.replace(tmp, config.DB_PATH)
    config.DB_PATH.with_suffix(".cloud").write_text("built from cloud_data/\n")


def export():
    """Write cloud_data/ from the local warehouse (fact_trip and silver.trips as empty tables)."""
    CLOUD_DIR.mkdir(exist_ok=True)
    con = duckdb.connect(str(config.DB_PATH), read_only=True)
    keep_empty = {("gold", "fact_trip"), ("silver", "trips")}
    tables = con.execute("SELECT schema_name, table_name, sql FROM duckdb_tables() "
                         "WHERE database_name = current_database() ORDER BY 1, 2").fetchall()
    views = con.execute("SELECT sql FROM duckdb_views() WHERE NOT internal "
                        "AND database_name = current_database() ORDER BY schema_name, view_name").fetchall()
    schemas = sorted({t[0] for t in tables} | {re.match(r"CREATE VIEW (\w+)\.", v[0]).group(1) for v in views})
    ddl = [f"CREATE SCHEMA IF NOT EXISTS {s}" for s in schemas] + [t[2].rstrip(";") for t in tables] \
        + [v[0].rstrip(";") for v in views]
    (CLOUD_DIR / "schema.sql").write_text(";\n".join(ddl) + ";\n")
    for schema, table, _ in tables:
        if (schema, table) in keep_empty:
            continue
        opts = "(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 500000)"
        if table == "fact_zone_hour":  # four parts, each under GitHub's 25 MB web-upload limit
            for part in range(4):
                con.execute(f"COPY (SELECT * EXCLUDE (part) FROM (SELECT *, ntile(4) OVER (ORDER BY service_key, "
                            f"pu_zone_key, date_key, hour_key) - 1 AS part FROM {schema}.{table}) WHERE part = {part} "
                            f"ORDER BY service_key, pu_zone_key, date_key, hour_key) "
                            f"TO '{CLOUD_DIR / f'{schema}_{table}__{part + 1}.parquet'}' {opts}")
        else:
            con.execute(f"COPY {schema}.{table} TO '{CLOUD_DIR / f'{schema}_{table}.parquet'}' {opts}")
    print(f"wrote {CLOUD_DIR}")


if __name__ == "__main__" and sys.argv[1:] == ["export"]:
    export()
