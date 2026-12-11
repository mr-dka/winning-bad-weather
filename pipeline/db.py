import duckdb

from . import config


def connect(read_only=False):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(config.DB_PATH), read_only=read_only)


def run_sql_file(con, name):
    con.execute((config.SQL_DIR / name).read_text())


def init(con):
    run_sql_file(con, "00_control.sql")
    run_sql_file(con, "01_contract.sql")
    run_sql_file(con, "10_silver_tables.sql")
    run_sql_file(con, "13_reconciliation.sql")
    run_sql_file(con, "20_gold_tables.sql")
    run_sql_file(con, "24_gold_views.sql")
    run_sql_file(con, "25_marts.sql")
