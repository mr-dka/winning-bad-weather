from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
ARCHIVE_DIR = RAW_DIR / "_archive"
FIXTURE_DIR = RAW_DIR / "_fixtures"
DB_PATH = DATA_DIR / "warehouse.duckdb"
SQL_DIR = ROOT / "sql"

WINDOW = ["2026-06", "2026-07", "2026-08", "2026-09"]
TLC_PUBLICATION_LAG_MONTHS = 2

# Last month without and first month with cbd_congestion_fee; profiled for drift evidence, never loaded to gold.
DRIFT_FIXTURES = [("green", "2024-12"), ("green", "2025-01")]

TRIP_URL = "https://d37ci6vzurychx.cloudfront.net/trip-data/{source}_tripdata_{period}.parquet"
TRIP_SOURCES = ["green", "yellow", "fhv", "fhvhv"]

ZONE_LOOKUP_URL = "https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv"

WEATHER_STATION = "USW00094728"  # NYC Central Park
WEATHER_URL = (
    "https://www.ncei.noaa.gov/oa/global-historical-climatology-network/hourly/"
    "access/by-year/{year}/psv/GHCNh_{station}_{year}.psv"
)


def trip_url(source, period):
    return TRIP_URL.format(source=source, period=period)


def trip_path(source, period, fixture=False):
    return (FIXTURE_DIR if fixture else RAW_DIR) / source / f"{source}_tripdata_{period}.parquet"


def weather_url(year):
    return WEATHER_URL.format(year=year, station=WEATHER_STATION)


def weather_path(year):
    return RAW_DIR / "weather" / f"GHCNh_{WEATHER_STATION}_{year}.psv"


def zone_lookup_path():
    return RAW_DIR / "reference" / "taxi_zone_lookup.csv"
