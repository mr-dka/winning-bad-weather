"""Open the warehouse in DuckDB's browser UI (read-only). Stop with Ctrl+C.

Close this before running run.py: DuckDB lets only one program write to the file at a time.
"""
import time

import duckdb

from pipeline import config

# The UI keeps its own settings database, so the session itself must be writable; the warehouse is attached read-only.
con = duckdb.connect()
path = str(config.DB_PATH).replace("'", "''")
con.execute(f"ATTACH '{path}' AS warehouse (READ_ONLY)")
con.execute("USE warehouse")
con.execute("CALL start_ui()")
print("Warehouse UI running at http://localhost:4213  (Ctrl+C to stop)")
try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    con.close()
