from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import config, extract

READERS = {
    "parquet": "read_parquet({paths}, union_by_name = true, filename = true)",
    "csv": "read_csv({paths}, header = true, filename = true)",
    "psv": "read_csv({paths}, delim = '|', header = true, all_varchar = true, union_by_name = true, filename = true)",
}

# Sources whose contract lists only the columns we use, so unlisted columns are not reported as new.
OPEN_CONTRACT_SOURCES = {"weather"}


@dataclass
class SourceFile:
    source: str
    period: str
    url: str
    path: Path
    fmt: str
    role: str = "window"
    may_be_unpublished: bool = False  # TLC months appear on a schedule; a 403 before first load means "not yet"


def trip_file(source, period, fixture=False):
    return SourceFile(source, period, config.trip_url(source, period),
                      config.trip_path(source, period, fixture), "parquet",
                      role="fixture" if fixture else "window", may_be_unpublished=not fixture)


def weather_file(year):
    return SourceFile("weather", str(year), config.weather_url(year), config.weather_path(year), "psv")


def zone_lookup_file():
    return SourceFile("taxi_zone_lookup", "static", config.ZONE_LOOKUP_URL, config.zone_lookup_path(), "csv")


def _sql_path(p):
    return "'" + str(p).replace("'", "''") + "'"


def _reader(fmt, paths):
    return READERS[fmt].format(paths=paths)


def _count(con, f):
    return con.execute(f"SELECT count(*) FROM {_reader(f.fmt, _sql_path(f.path))}").fetchone()[0]


def _current(con, f):
    return con.execute(
        "SELECT status, etag, sha256 FROM control.load_control WHERE source = ? AND period = ?",
        [f.source, f.period],
    ).fetchone()


def _log(con, f, action, etag=None, sha=None, rows=None, message=None):
    con.execute(
        """INSERT INTO control.load_log (source, period, action, etag, sha256, row_count, message, logged_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [f.source, f.period, action, etag, sha, rows, message, datetime.now()],
    )


def _upsert_control(con, f, status, etag=None, length=None, sha=None, rows=None):
    con.execute(
        """INSERT OR REPLACE INTO control.load_control
           (source, period, role, file_url, local_path, etag, content_length, sha256, row_count, status, loaded_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [f.source, f.period, f.role, f.url, str(f.path) if status in ("loaded", "quarantined") else None,
         etag, length, sha, rows, status, datetime.now()],
    )


def _record_schema(con, f):
    cols = con.execute(f"DESCRIBE SELECT * FROM {_reader(f.fmt, _sql_path(f.path))}").fetchall()
    now = datetime.now()
    con.execute("DELETE FROM control.schema_inventory WHERE source = ? AND period = ?", [f.source, f.period])
    con.executemany(
        """INSERT INTO control.schema_inventory
           (source, period, column_position, column_name, data_type, observed_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [[f.source, f.period, i, c[0], c[1], now] for i, c in enumerate(cols, 1) if c[0] != "filename"],
    )


def _check_contract(con, f):
    """Compare the file's columns with the contract. Returns (failures, warnings) as column-name lists."""
    con.execute("DELETE FROM control.contract_results WHERE source = ? AND period = ?", [f.source, f.period])
    con.execute(
        """INSERT INTO control.contract_results
           SELECT ?, ?, c.column_name,
                  CASE WHEN c.required THEN 'missing_required' ELSE 'missing_optional' END,
                  CASE WHEN c.required THEN 'fail' ELSE 'info' END, now()
           FROM control.schema_contract c
           WHERE c.source = ?
             AND lower(c.column_name) NOT IN (SELECT lower(column_name) FROM control.schema_inventory
                                              WHERE source = ? AND period = ?)""",
        [f.source, f.period, f.source, f.source, f.period],
    )
    if f.source not in OPEN_CONTRACT_SOURCES:
        con.execute(
            """INSERT INTO control.contract_results
               SELECT ?, ?, s.column_name, 'new_column', 'warn', now()
               FROM control.schema_inventory s
               WHERE s.source = ? AND s.period = ?
                 AND lower(s.column_name) NOT IN (SELECT lower(column_name) FROM control.schema_contract
                                                  WHERE source = ?)""",
            [f.source, f.period, f.source, f.period, f.source],
        )
    rows = con.execute(
        "SELECT severity, column_name FROM control.contract_results WHERE source = ? AND period = ?",
        [f.source, f.period],
    ).fetchall()
    return [c for s, c in rows if s == "fail"], [c for s, c in rows if s == "warn"]


def _archive(f, old_sha):
    """Raw files are never overwritten: the replaced version moves to the archive for replay."""
    dest = config.ARCHIVE_DIR / f.source / f"{f.path.stem}.{(old_sha or 'unknown')[:12]}{f.path.suffix}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    f.path.replace(dest)
    return dest


def load(con, f):
    """Land one source file in bronze. Idempotent: unchanged files are skipped, restated files replaced."""
    prev = _current(con, f)
    was_landed = prev is not None and prev[0] in ("loaded", "quarantined")

    try:
        etag, length = extract.head(f.url)
    except extract.NotPublished as e:
        if f.may_be_unpublished and not was_landed:
            _upsert_control(con, f, "not_published")
            _log(con, f, "not_published", message=str(e))
            print(f"  {f.source} {f.period}: not published yet")
            return "not_published"
        reason = "previously loaded file is no longer available" if was_landed else "file expected but missing"
        _log(con, f, "failed", message=f"{reason}: {e}")
        if not was_landed:
            _upsert_control(con, f, "failed")
        print(f"  {f.source} {f.period}: FAILED - {reason} ({e})")
        return "failed"
    except Exception as e:  # noqa: BLE001 - network errors must reach the load log
        _log(con, f, "failed", message=repr(e))
        print(f"  {f.source} {f.period}: FAILED - {e!r}")
        return "failed"

    if was_landed and etag and prev[1] == etag and f.path.exists():
        _log(con, f, "unchanged", etag=etag, sha=prev[2])
        print(f"  {f.source} {f.period}: unchanged, skipped")
        return "unchanged"

    incoming = f.path.with_name(f.path.name + ".incoming")
    try:
        extract.download(f.url, incoming)
        sha = extract.sha256(incoming)
        if f.path.exists() and extract.sha256(f.path) == sha:
            incoming.unlink()
            _upsert_control(con, f, prev[0] if was_landed else "loaded", etag, length, sha, _count(con, f))
            _log(con, f, "unchanged", etag=etag, sha=sha, message="etag changed, content identical")
            print(f"  {f.source} {f.period}: content identical, kept")
            return "unchanged"

        archived = _archive(f, prev[2] if was_landed else None) if f.path.exists() else None
        incoming.replace(f.path)
        rows = _count(con, f)
        _record_schema(con, f)
        failures, warnings = _check_contract(con, f)

        action = "restated" if was_landed else "initial"
        status = "quarantined" if failures else "loaded"
        notes = []
        if archived:
            notes.append(f"previous version archived to {archived.name}")
        if failures:
            notes.append("QUARANTINED, missing required: " + ", ".join(failures))
        if warnings:
            notes.append("new columns: " + ", ".join(warnings))
        _upsert_control(con, f, status, etag, length, sha, rows)
        _log(con, f, action, etag=etag, sha=sha, rows=rows, message="; ".join(notes) or None)
        print(f"  {f.source} {f.period}: {action}, {rows:,} rows" + (f" ({'; '.join(notes)})" if notes else ""))
        return "quarantined" if failures else action
    except Exception as e:  # noqa: BLE001 - every failure must reach the load log
        incoming.unlink(missing_ok=True)
        if not was_landed:
            _upsert_control(con, f, "failed", etag, length)
        _log(con, f, "failed", etag=etag, message=repr(e))
        print(f"  {f.source} {f.period}: FAILED - {e!r}")
        return "failed"


def _loaded_paths(con, source):
    rows = con.execute(
        """SELECT local_path FROM control.load_control
           WHERE source = ? AND role = 'window' AND status = 'loaded' ORDER BY period""",
        [source],
    ).fetchall()
    return [r[0] for r in rows if Path(r[0]).exists()]


def refresh_views(con):
    """Bronze is the landed files themselves; views expose only files that passed the contract."""
    for source in config.TRIP_SOURCES:
        files = _loaded_paths(con, source)
        if files:
            paths = "[" + ", ".join(_sql_path(p) for p in files) + "]"
            con.execute(f"""
                CREATE OR REPLACE VIEW bronze.{source}_trips AS
                SELECT *, regexp_extract(filename, '(\\d{{4}}-\\d{{2}})\\.parquet$', 1) AS source_period
                FROM {_reader("parquet", paths)}""")

    weather = _loaded_paths(con, "weather")
    if weather:
        paths = "[" + ", ".join(_sql_path(p) for p in weather) + "]"
        con.execute(f"CREATE OR REPLACE VIEW bronze.weather_ghcnh AS SELECT * FROM {_reader('psv', paths)}")

    zones = _loaded_paths(con, "taxi_zone_lookup")
    if zones:
        con.execute(f"CREATE OR REPLACE VIEW bronze.taxi_zone_lookup AS "
                    f"SELECT * FROM {_reader('csv', _sql_path(zones[0]))}")
