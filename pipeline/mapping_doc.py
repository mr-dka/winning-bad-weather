"""Write docs/SOURCE_TO_TARGET.md from the mapping the silver build actually uses (build_silver.MAPPING)."""
from datetime import date

from .build_silver import MAPPING, TARGET

SOURCES = [("fhvhv", "HVFHV (Uber, Lyft)"), ("yellow", "Yellow taxi"), ("green", "Green taxi"), ("fhv", "FHV (other bases)")]

GOLD_DERIVATIONS = [
    ("date_key", "silver.pickup_ts", "yyyymmdd of the local pickup date -> dim_date"),
    ("hour_key", "silver.pickup_ts", "local clock hour 0-23 -> dim_hour"),
    ("pu_zone_key / do_zone_key", "pu_zone_id / do_zone_id", "LocationID; 264, NULL or not in lookup -> 0 (unknown)"),
    ("service_key", "service_code + pickup date", "dim_service row valid on the pickup date"),
    ("rate_code_key", "rate_code_id", "TLC RatecodeID; NULL -> 0; app-dispatched sources -> -1"),
    ("payment_type_key", "payment_type_id", "TLC code + 1 (0 = Flex Fare -> 1); NULL -> 0; app-dispatched -> -1"),
    ("weather_hour_key", "silver.pickup_ts", "yyyymmddhh of the local pickup hour -> dim_weather_hour"),
    ("pay_rule_key", "pickup date, is_wav, do_zone_id", "rule in force on the date x WAV x out-of-town (dropoff 265); non-HVFHV -> -1"),
    ("wait_to_arrival_sec", "request_ts, on_scene_ts", "seconds between them; NULL for wait outliers"),
    ("wait_curb_sec", "on_scene_ts, pickup_ts", "seconds between them; NULL for wait outliers"),
    ("min_pay_floor", "trip_miles, trip_minutes, dim_pay_rule", "per_mile x miles + per_minute x minutes, rounded to cents"),
    ("is_negative_take", "driver_pay, base_fare", "1 if driver_pay > base_fare (HVFHV only)"),
    ("is_below_floor", "driver_pay, min_pay_floor", "1 if driver_pay < floor - $0.01 (HVFHV only)"),
]

EXCLUSIONS = [
    ("pickup_outside_file_month", "pickup time missing or not in the file's month"),
    ("dropoff_before_pickup", "dropoff earlier than pickup"),
    ("duration_over_6h", "dropoff more than 6 hours after pickup"),
    ("negative_amount", "base fare, driver pay or total below zero"),
    ("duplicate", "same service, base, times, zones, miles, fare, pay, total and tips as another row; the most complete copy is kept"),
]


def _cell(source, col):
    expr, _ = MAPPING[source].get(col, (None, []))
    if expr is None:
        return "—"
    return f"`{expr}`"


def write(path):
    lines = [
        "# Source-to-target mapping",
        "",
        f"Generated from `pipeline/build_silver.py` on {date.today().isoformat()} (`python3 run.py docs`), so it always",
        "matches the code. **—** = the source does not report this column; it is loaded as NULL. A column that exists",
        "in the mapping but is missing from a particular file (schema drift, e.g. `cbd_congestion_fee` before",
        "January 2025) is also loaded as NULL, never as 0.",
        "",
        "## Raw files -> silver.trips",
        "",
        "| Silver column | Type | " + " | ".join(label for _, label in SOURCES) + " |",
        "|---|---|" + "---|" * len(SOURCES),
    ]
    for col, typ in TARGET:
        lines.append(f"| {col} | {typ} | " + " | ".join(_cell(s, col) for s, _ in SOURCES) + " |")
    lines += [
        "",
        "Added by the build for every row: `source`, `source_period` (file month), `exclude_reason`, and the warning",
        "flags `warn_zone_unknown`, `warn_wait_outlier`, `warn_negative_take`, `warn_zero_distance`.",
        "",
        "## Exclusion rules (silver -> gold)",
        "",
        "Rows are never deleted. The first matching rule sets `exclude_reason`; only rows with no reason reach gold.",
        "",
        "| exclude_reason | Rule |",
        "|---|---|",
    ]
    lines += [f"| {r} | {d} |" for r, d in EXCLUSIONS]
    lines += [
        "",
        "## silver.trips -> gold.fact_trip (derived columns)",
        "",
        "Measures not listed (miles, minutes, fares, pay, tips, tolls, fees, total, passengers) are copied unchanged.",
        "",
        "| Gold column | From | Rule |",
        "|---|---|---|",
    ]
    lines += [f"| {g} | {f} | {r} |" for g, f, r in GOLD_DERIVATIONS]
    lines += [
        "",
        "## Weather: GHCNh reports -> silver.weather_hour -> gold.dim_weather_hour",
        "",
        "| Target | From | Rule |",
        "|---|---|---|",
        "| hour_local | DATE (UTC) | truncated to the hour, converted to America/New_York; the repeated daylight-saving hour is merged |",
        "| precip_mm | precipitation, precipitation_Report_Type | latest routine (FM15) report in the UTC hour; specials (FM16) ignored; no report = 0 |",
        "| temp_c | temperature | average of the hour's reports |",
        "| rain_band | precip_mm | dry 0, light < 2.5, moderate 2.5-7.6, heavy > 7.6 mm/hr (NWS) |",
        "| is_heat | temp_c | >= 32 C |",
    ]
    path.write_text("\n".join(lines) + "\n")
