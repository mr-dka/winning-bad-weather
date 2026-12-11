"""Export the files behind the Winning Bad Weather dashboard (python3 run.py export).

  docs/dashboard/hourly.csv   one row per local hour x company (Uber, Lyft, Yellow taxi) x pickup borough:
                              sums and their counts, so any filter can recompute rates without averaging averages
  docs/dashboard/zones.csv    one row per pickup zone x company (Uber, Lyft) x weather (dry, rain)
  docs/dashboard/matched.json rain vs matched dry hours (same month, clock hour, day type), with 95% day-bootstrap
                              intervals - the D6 method from pipeline/analyze.py; {rows, meta} with this file's code

All read from gold (fact_zone_hour + dimensions); nothing here changes the warehouse.
"""
import json
from pathlib import Path

import pandas as pd

from . import analyze, config

OUT = config.ROOT / "docs" / "dashboard"

HOURLY_SQL = """
SELECT strftime(w.hour_local, '%Y-%m-%d %H:00') AS hour,
       d.month_name[1:3] AS month,
       CASE WHEN d.is_weekend OR coalesce(d.is_holiday, false) THEN 'Weekend/holiday' ELSE 'Weekday' END AS day_type,
       h.time_band, f.hour_key AS hour_of_day,
       w.rain_band_analysis AS rain, round(w.precip_mm, 1) AS precip_mm, round(w.temp_c, 1) AS temp_c,
       w.is_heat::INT AS heat,
       s.company,
       CASE WHEN z.borough IN ('Manhattan', 'Brooklyn', 'Queens', 'Bronx', 'Staten Island') THEN z.borough
            ELSE 'Other/unknown' END AS borough,
       sum(f.trip_count) AS trips,
       round(sum(f.base_fare_sum), 2) AS fare, sum(f.base_fare_count) AS fare_n,
       round(sum(f.driver_pay_sum), 2) AS pay, sum(f.driver_pay_count) AS pay_n,
       sum(f.negative_take_count) AS neg, sum(f.below_floor_count) AS below, sum(f.floor_trip_count) AS floor_n,
       sum(f.wait_to_arrival_sec_sum) AS wait_s, sum(f.wait_to_arrival_count) AS wait_n,
       sum(f.wav_trip_count) AS wav
FROM gold.fact_zone_hour f
JOIN gold.dim_weather_hour w USING (weather_hour_key)
JOIN gold.dim_date d USING (date_key)
JOIN gold.dim_hour h USING (hour_key)
JOIN gold.dim_service s USING (service_key)
JOIN gold.dim_zone z ON z.zone_key = f.pu_zone_key
WHERE s.company IN ('Uber', 'Lyft', 'Yellow taxi') AND w.weather_hour_key > 0
GROUP BY ALL
ORDER BY hour, company, borough
"""

ZONES_SQL = """
WITH hrs AS (
    SELECT CASE WHEN rain_band_analysis = 'dry' THEN 'Dry' ELSE 'Rain' END AS weather, count(*) AS hours
    FROM gold.dim_weather_hour
    WHERE hour_local IN (SELECT DISTINCT w.hour_local FROM gold.fact_zone_hour f
                         JOIN gold.dim_weather_hour w USING (weather_hour_key) WHERE w.weather_hour_key > 0)
    GROUP BY 1)
SELECT z.zone_key, z.zone_name AS zone, z.borough, z.is_airport::INT AS airport, z.is_crz_approx::INT AS crz,
       s.company,
       CASE WHEN w.rain_band_analysis = 'dry' THEN 'Dry' ELSE 'Rain' END AS weather,
       any_value(hrs.hours) AS hours,
       sum(f.trip_count) AS trips,
       round(sum(f.base_fare_sum), 2) AS fare, round(sum(f.driver_pay_sum), 2) AS pay, sum(f.driver_pay_count) AS pay_n,
       sum(f.wait_to_arrival_sec_sum) AS wait_s, sum(f.wait_to_arrival_count) AS wait_n
FROM gold.fact_zone_hour f
JOIN gold.dim_weather_hour w USING (weather_hour_key)
JOIN gold.dim_service s USING (service_key)
JOIN gold.dim_zone z ON z.zone_key = f.pu_zone_key
JOIN hrs ON hrs.weather = CASE WHEN w.rain_band_analysis = 'dry' THEN 'Dry' ELSE 'Rain' END
WHERE s.company IN ('Uber', 'Lyft') AND w.weather_hour_key > 0 AND z.zone_key > 0
GROUP BY ALL
ORDER BY z.zone_key, s.company, weather
"""

BAND_NAME = {"light": "Light rain", "moderate_or_heavy": "Moderate/heavy rain"}


def _matched_rows(con):
    hourly = con.sql(analyze.HOURLY_SQL.format(zone_col="'all'")).df()
    hourly["off_day"] = hourly["off_day"].astype(bool)
    wet = analyze._matched(hourly, ["company", "zone_group"])
    rows = []

    def add(band, company, metric, unit, value, expected, ci):
        rows.append({"band": BAND_NAME[band], "company": company, "metric": metric, "unit": unit,
                     "value": round(float(value), 4), "expected": None if expected is None else round(float(expected), 4),
                     "ci_low": round(float(ci[0]), 4), "ci_high": round(float(ci[1]), 4)})

    for band in analyze.BANDS:
        for c in analyze.COMPANIES:
            w = wet[(wet["company"] == c) & (wet["band"] == band)]
            s = analyze._summarize(w)
            ci = analyze._bootstrap(w, lambda x: x["trips"].sum() / x["b_trips"].sum() - 1)
            add(band, c, "Demand change", "%", 100 * s["demand_uplift"], None, 100 * ci)
            add(band, c, "Trips per hour", "trips", s["trips_per_hour"], s["expected_per_hour"], (0, 0))
            if c == "Yellow taxi":
                continue
            ci = analyze._bootstrap(w, lambda x: 100 * ((1 - x["pay"].sum() / x["fare"].sum()) - (
                1 - (x["pay_n"] * x["b_pay_per"]).sum() / (x["fare_n"] * x["b_fare_per"]).sum())))
            add(band, c, "Take rate change", "pts", 100 * (s["take_rate"] - s["expected_take_rate"]), None, ci)
            add(band, c, "Take rate", "%", 100 * s["take_rate"], 100 * s["expected_take_rate"], (0, 0))
            ci = analyze._bootstrap(w, lambda x: x["pay"].sum() / x["pay_n"].sum()
                                    - (x["pay_n"] * x["b_pay_per"]).sum() / x["pay_n"].sum())
            add(band, c, "Driver pay change", "$", s["avg_pay"] - s["expected_avg_pay"], None, ci)
            add(band, c, "Average driver pay", "$", s["avg_pay"], s["expected_avg_pay"], (0, 0))
            ci = analyze._bootstrap(w, lambda x: (x["wait_s"].sum() / x["wait_n"].sum()
                                                  - (x["wait_n"] * x["b_wait"]).sum() / x["wait_n"].sum()) / 60)
            add(band, c, "Wait change", "min", s["wait_min"] - s["expected_wait_min"], None, ci)
            add(band, c, "Wait to arrival", "min", s["wait_min"], s["expected_wait_min"], (0, 0))
        wl = wet[(wet["company"] == "Lyft") & (wet["band"] == band)]
        wu = wet[(wet["company"] == "Uber") & (wet["band"] == band)]
        both = pd.concat([wl, wu])  # same row order as analyze.py, so the bootstrap draws match D6
        share = analyze._lyft_share_of_extra(wl, wu)
        ci = analyze._bootstrap(both, lambda x: analyze._lyft_share_of_extra(x[x["company"] == "Lyft"],
                                                                             x[x["company"] == "Uber"]))
        normal = wl["b_trips"].sum() / (wl["b_trips"].sum() + wu["b_trips"].sum())
        add(band, "Lyft", "Share of extra trips", "%", 100 * share, 100 * normal, 100 * ci)
    return rows


def build(con):
    OUT.mkdir(parents=True, exist_ok=True)
    con.sql(HOURLY_SQL).write_csv(str(OUT / "hourly.csv"))
    con.sql(ZONES_SQL).write_csv(str(OUT / "zones.csv"))
    rows = _matched_rows(con)
    meta = [
        {"label": "export_dashboard.py", "value": Path(__file__).read_text(), "type": "code", "lang": "python"},
        {"label": "analyze.py (matching and bootstrap)", "value": Path(analyze.__file__).read_text(),
         "type": "code", "lang": "python"},
        {"label": "Input", "value": "data/warehouse.duckdb, gold.fact_zone_hour, June-September 2026"},
        {"label": "Method", "value": "Each wet hour vs dry hours of the same month, clock hour and day type; "
                                     f"95% interval from {analyze.N_BOOT} resamples of rainy days (seed {analyze.SEED})"},
    ]
    (OUT / "matched.json").write_text(json.dumps({"rows": rows, "meta": meta}, indent=1))
    return [OUT / "hourly.csv", OUT / "zones.csv", OUT / "matched.json"]
