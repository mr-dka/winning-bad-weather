"""D6: three example queries against the gold star schema, with charts.

Raw band averages are confounded: rain hours are not spread evenly over the day, the week or the summer. Every wet
hour is therefore compared with the dry hours of the same month, the same clock hour and the same day type
(weekday vs weekend/holiday) - a matched baseline. Uncertainty comes from a day-level bootstrap: rainy days are
resampled with replacement, because hours inside one storm are not independent.

Output: docs/D6_ANALYSIS.md and docs/d6/*.png (python3 run.py analyze).
"""
from datetime import datetime

import matplotlib
import numpy as np
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from . import config  # noqa: E402
from .profile import _md  # noqa: E402

OUT_DIR = config.ROOT / "docs" / "d6"
REPORT = config.ROOT / "docs" / "D6_ANALYSIS.md"
COMPANIES = ["Lyft", "Uber", "Yellow taxi"]
COLORS = {"Uber": "#000000", "Lyft": "#FF00BF", "Yellow taxi": "#F2B705"}
BANDS = ["light", "moderate_or_heavy"]
SHORT = {"light": "light", "moderate_or_heavy": "mod/heavy"}
BAND_LABEL = {"dry": "Dry", "light": "Light rain", "moderate_or_heavy": "Moderate/heavy rain"}
CELL = ["month", "hour_key", "off_day"]
N_BOOT = 1000
SEED = 667

# Query 1-3 all start from this one star join: fact_zone_hour -> weather hour, date, service (and zone for Q3).
HOURLY_SQL = """
SELECT w.hour_local, w.rain_band_analysis AS band, d.date_key, d.month, f.hour_key, h.time_band,
       (d.is_weekend OR coalesce(d.is_holiday, false)) AS off_day,
       s.company, {zone_col} AS zone_group,
       sum(f.trip_count)              AS trips,
       sum(f.trip_minutes_sum)        AS minutes,
       sum(f.base_fare_sum)           AS fare,
       sum(f.base_fare_count)         AS fare_n,
       sum(f.driver_pay_sum)          AS pay,
       sum(f.driver_pay_count)        AS pay_n,
       sum(f.negative_take_count)     AS neg,
       sum(f.below_floor_count)       AS below,
       sum(f.floor_trip_count)        AS floor_n,
       sum(f.wait_to_arrival_sec_sum) AS wait_s,
       sum(f.wait_to_arrival_count)   AS wait_n
FROM gold.fact_zone_hour f
JOIN gold.dim_weather_hour w USING (weather_hour_key)
JOIN gold.dim_date d USING (date_key)
JOIN gold.dim_hour h USING (hour_key)
JOIN gold.dim_service s USING (service_key)
JOIN gold.dim_zone z ON z.zone_key = f.pu_zone_key
WHERE s.company IN ('Uber', 'Lyft', 'Yellow taxi') AND w.weather_hour_key > 0
GROUP BY ALL
"""


DECOMP_SQL = """
SELECT s.company, w.rain_band_analysis AS band,
       count(*) AS trips,
       avg(f.base_fare) AS base_fare, avg(f.driver_pay) AS driver_pay,
       avg(f.base_fare - f.driver_pay) AS platform_take,
       avg(coalesce(f.tolls, 0)) AS tolls, avg(coalesce(f.cbd_congestion_fee, 0)) AS cbd_fee,
       avg(coalesce(f.congestion_surcharge, 0)) AS congestion_surcharge, avg(coalesce(f.airport_fee, 0)) AS airport_fee,
       avg(coalesce(f.tips, 0)) AS tips,
       100 * (1 - sum(f.driver_pay) / sum(f.base_fare)) AS take_rate_pct,
       100 * avg(f.is_negative_take) AS negative_take_pct
FROM gold.fact_trip f
JOIN gold.dim_service s USING (service_key)
JOIN gold.dim_weather_hour w USING (weather_hour_key)
WHERE s.company IN ('Uber', 'Lyft') AND w.weather_hour_key > 0
GROUP BY 1, 2
ORDER BY 1 DESC, 2  -- dry, light, moderate_or_heavy sort alphabetically
"""

YELLOW_SQL = """
SELECT w.rain_band_analysis AS band,
       count(*) AS yellow_trips,
       100 * avg((f.request_source IS NOT NULL)::INT) AS app_booked_pct,           -- Flex Fare, any app
       100 * avg(coalesce(f.request_source = 'HV0003', false)::INT) AS via_uber_pct,  -- NULL = street hail
       100 * avg(coalesce(f.request_source = 'HV0005', false)::INT) AS via_lyft_pct,
       100 * sum((f.request_source = 'HV0005')::INT)
           / nullif(sum((f.request_source IN ('HV0003', 'HV0005'))::INT), 0) AS lyft_share_of_uber_lyft_bookings_pct
FROM gold.fact_trip f
JOIN gold.dim_service s USING (service_key)
JOIN gold.dim_weather_hour w USING (weather_hour_key)
WHERE s.company = 'Yellow taxi' AND w.weather_hour_key > 0
GROUP BY 1
ORDER BY 1
"""


def _save(fig, name):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(OUT_DIR / name, dpi=150)
    plt.close(fig)
    return f"![{name}](d6/{name})"


def _matched(df, keys):
    """Attach the matched dry baseline to every wet hour. keys = grouping beyond the matching cell."""
    num = ["trips", "minutes", "fare", "fare_n", "pay", "pay_n", "neg", "below", "floor_n", "wait_s", "wait_n"]
    dry = df[df["band"] == "dry"]
    base = dry.groupby(keys + CELL)[num].sum()
    base["dry_hours"] = dry.groupby(keys + CELL)["hour_local"].nunique()
    # Per-hour baseline rates in the cell.
    b = pd.DataFrame(index=base.index)
    b["b_trips"] = base["trips"] / base["dry_hours"]
    b["b_fare_per"] = base["fare"] / base["fare_n"]
    b["b_pay_per"] = base["pay"] / base["pay_n"]
    b["b_neg"] = base["neg"] / base["pay_n"]
    b["b_below"] = base["below"] / base["floor_n"]
    b["b_wait"] = base["wait_s"] / base["wait_n"]
    b["b_ppm"] = base["pay"] / base["minutes"]
    b["dry_hours"] = base["dry_hours"]
    wet = df[df["band"] != "dry"].merge(b.reset_index(), on=keys + CELL, how="inner")
    return wet


def _summarize(wet):
    """Matched comparison for one set of wet hours (already filtered to one company/band/group)."""
    s = wet.sum(numeric_only=True)
    w_fare = (wet["fare_n"] * wet["b_fare_per"]).sum()
    w_pay = (wet["pay_n"] * wet["b_pay_per"]).sum()
    out = {
        "wet_hours": wet["hour_local"].nunique(),
        "trips_per_hour": s["trips"] / wet["hour_local"].nunique(),
        "expected_per_hour": s["b_trips"] / wet["hour_local"].nunique(),
        "demand_uplift": s["trips"] / s["b_trips"] - 1,
    }
    if s["pay_n"] > 0:
        out.update({
            "take_rate": 1 - s["pay"] / s["fare"],
            "expected_take_rate": 1 - w_pay / w_fare,
            "avg_pay": s["pay"] / s["pay_n"],
            "expected_avg_pay": w_pay / s["pay_n"],
            "avg_fare": s["fare"] / s["fare_n"],
            "expected_avg_fare": w_fare / s["fare_n"],
            "neg_share": s["neg"] / s["pay_n"],
            "expected_neg_share": (wet["pay_n"] * wet["b_neg"]).sum() / s["pay_n"],
            "below_share": s["below"] / s["floor_n"],
            "expected_below_share": (wet["floor_n"] * wet["b_below"]).sum() / s["floor_n"],
        })
    if s["pay_n"] > 0 and s["minutes"] > 0:
        out.update({
            "pay_per_min": s["pay"] / s["minutes"],
            "expected_pay_per_min": (wet["minutes"] * wet["b_ppm"]).sum() / s["minutes"],
        })
    if s["wait_n"] > 0:
        out.update({
            "wait_min": s["wait_s"] / s["wait_n"] / 60,
            "expected_wait_min": (wet["wait_n"] * wet["b_wait"]).sum() / s["wait_n"] / 60,
        })
    return out


def _bootstrap(wet, stat, n=N_BOOT, seed=SEED):
    """95% interval for stat(wet) by resampling rainy days (date_key) with replacement."""
    rng = np.random.default_rng(seed)
    days = np.sort(wet["date_key"].unique())  # sorted: query row order is not fixed, the draws must be
    groups = {d: g for d, g in wet.groupby("date_key")}
    vals = []
    for _ in range(n):
        pick = rng.choice(days, size=len(days), replace=True)
        vals.append(stat(pd.concat([groups[d] for d in pick], ignore_index=True)))
    return np.nanpercentile(vals, [2.5, 97.5])


def _lyft_share_of_extra(wet_l, wet_u):
    extra_l = wet_l["trips"].sum() - wet_l["b_trips"].sum()
    extra_u = wet_u["trips"].sum() - wet_u["b_trips"].sum()
    return extra_l / (extra_l + extra_u)


def _slower_boroughs(q3b):
    p = q3b.pivot(index="borough", columns="company", values="wait_min")
    slower = p[p["Lyft"] > p["Uber"]]
    if slower.empty:
        return "Lyft is faster than Uber in rain in every borough."
    parts = [f"{b} ({r['Lyft']:.2f} vs {r['Uber']:.2f} min)" for b, r in slower.iterrows()]
    return ("Lyft keeps its lead in rain everywhere except " + ", ".join(parts)
            + ", where its waits rise most against matched dry hours.")


def build(con):
    hourly = con.sql(HOURLY_SQL.format(zone_col="'all'")).df()
    by_boro = con.sql(HOURLY_SQL.format(zone_col="z.borough")).df()
    for d in (hourly, by_boro):
        d["off_day"] = d["off_day"].astype(bool)
    wet = _matched(hourly, ["company", "zone_group"])

    out = []
    add = out.append
    add("# D6 — Information delivery examples: does rain help Lyft or Uber?")
    add("")
    add("Client: Lyft, NYC Marketplace Strategy team. Each output names its user, the question it answers and the "
        "gold tables it reads. They are examples of what the warehouse delivers, not a statistical study.")
    add("")
    add("| # | Output | User | Question | Gold tables |")
    add("|---|---|---|---|---|")
    add("| 1 | Rain demand share | Head of Marketplace Strategy | When rain raises demand, who picks up the extra trips? | fact_zone_hour, dim_weather_hour, dim_date, dim_hour, dim_service |")
    add("| 2 | Take rate and pay in rain | Pricing, Driver Ops | How much of each fare does Lyft keep in rain, and what happens to driver pay? | fact_zone_hour, dim_weather_hour, dim_service, dim_pay_rule |")
    add("| 3 | Waits in rain, by borough | Rider Experience | Does Lyft still reach riders faster in rain, and where does it slip? | fact_zone_hour, dim_weather_hour, dim_service, dim_zone |")
    add("| 4 | Rain pay-gap view | Driver Operations lead | Does Uber pay more per trip-minute than Lyft in rain, where, and how many trips fall below the TLC minimum? | fact_zone_hour, dim_service, dim_weather_hour, dim_zone, dim_hour, dim_pay_rule |")
    add("| 5 | Wait-spike chart by time of day | Rider Experience analyst | How much do waits rise in rainy peak hours? | fact_zone_hour, dim_hour, dim_service, dim_weather_hour |")
    add("| 6 | Take-rate decomposition | Pricing manager | Where does each fare go, wet vs dry; how many trips are negative-take? | fact_trip, dim_service, dim_weather_hour |")
    add("| 7 | Who books the yellow cabs (bonus) | Head of Marketplace Strategy | What share of yellow trips do Uber and Lyft book, and does it rise in rain? | fact_trip, dim_service, dim_weather_hour |")
    add("")
    add(f"Generated by `python3 run.py analyze` on {datetime.now():%Y-%m-%d %H:%M} from `data/warehouse.duckdb` "
        "(gold star schema). June–September 2026, Central Park weather, HVFHV trips by platform plus yellow taxi as a "
        "reference.")
    add("")
    add("**Method.** A raw dry-vs-rain average mixes rain with everything else that changes demand: rain hours are "
        "not spread evenly over the clock, the week or the summer. Each wet hour is therefore compared with the "
        "*matched baseline*: the dry hours of the **same month, same clock hour and same day type** (weekday vs "
        "weekend/holiday). Trips are summed over wet hours and divided by the baseline's expected trips; take rate, "
        "driver pay and waits are compared with the baseline value weighted by the wet hours' own trip mix. 95% "
        f"intervals come from resampling rainy **days** with replacement ({N_BOOT:,} draws), because the hours of one "
        "storm are not independent. Every wet hour found at least one matched dry hour.")
    add("")
    add("Rain bands (NWS, mm per hour, latest routine report): light < 2.5; moderate ≥ 2.5 and heavy > 7.6 are "
        "merged because there are only 10 heavy hours.")
    add("")

    # ---------------- Query 1: demand ----------------
    add("## Query 1 — When rain raises demand, who picks up the extra trips?")
    add("")
    add("Users: Marketplace Strategy. Star join: `fact_zone_hour` → `dim_weather_hour`, `dim_date`, `dim_hour`, "
        "`dim_service`.")
    add("")
    add("```sql")
    add("-- per company and local hour; the matched baseline is applied in Python (pipeline/analyze.py)")
    add(HOURLY_SQL.format(zone_col="'all'").strip())
    add("```")
    add("")
    rows = []
    for band in BANDS:
        for c in COMPANIES:
            w = wet[(wet["company"] == c) & (wet["band"] == band)]
            s = _summarize(w)
            lo, hi = _bootstrap(w, lambda x: x["trips"].sum() / x["b_trips"].sum() - 1)
            rows.append({"band": BAND_LABEL[band], "company": c, "wet_hours": s["wet_hours"],
                         "trips_per_hour": s["trips_per_hour"], "expected_per_hour": s["expected_per_hour"],
                         "uplift_pct": 100 * s["demand_uplift"], "ci_low": 100 * lo, "ci_high": 100 * hi})
    q1 = pd.DataFrame(rows)
    raw = con.sql("""SELECT company, rain_band_analysis AS band, trips_per_hour FROM gold.v_metrics_by_rain
                     WHERE company IN ('Uber', 'Lyft', 'Yellow taxi')""").df()
    raw_up = {}
    for c in COMPANIES:
        r = raw[raw["company"] == c].set_index("band")["trips_per_hour"]
        for band in BANDS:
            raw_up[(BAND_LABEL[band], c)] = 100 * (r[band] / r["dry"] - 1)
    q1["raw_uplift_pct"] = [raw_up[(b, c)] for b, c in zip(q1["band"], q1["company"])]
    add(_md(q1, "{:,.1f}"))
    add("")
    add("`uplift_pct` = matched change in trips per hour vs comparable dry hours, with its 95% interval. "
        "`raw_uplift_pct` = the naive comparison from `gold.v_metrics_by_rain`, for contrast.")
    add("")

    share_rows = []
    for band in BANDS:
        wl = wet[(wet["company"] == "Lyft") & (wet["band"] == band)]
        wu = wet[(wet["company"] == "Uber") & (wet["band"] == band)]
        base_share = wl["b_trips"].sum() / (wl["b_trips"].sum() + wu["b_trips"].sum())
        wet_share = wl["trips"].sum() / (wl["trips"].sum() + wu["trips"].sum())
        extra = _lyft_share_of_extra(wl, wu)
        both = pd.concat([wl, wu])
        lo, hi = _bootstrap(both, lambda x: _lyft_share_of_extra(x[x["company"] == "Lyft"],
                                                                 x[x["company"] == "Uber"]))
        share_rows.append({"band": BAND_LABEL[band], "lyft_share_expected_pct": 100 * base_share,
                           "lyft_share_actual_pct": 100 * wet_share, "lyft_share_of_extra_trips_pct": 100 * extra,
                           "ci_low": 100 * lo, "ci_high": 100 * hi})
    q1s = pd.DataFrame(share_rows)
    add("Lyft's share of Uber + Lyft trips, and of the *extra* trips rain creates:")
    add("")
    add(_md(q1s, "{:,.1f}"))
    add("")

    fig, ax = plt.subplots(figsize=(7, 3.6))
    x = np.arange(len(BANDS))
    width = 0.26
    for i, c in enumerate(COMPANIES):
        d = q1[q1["company"] == c]
        ax.bar(x + (i - 1) * width, d["uplift_pct"], width, color=COLORS[c], label=c,
               yerr=[d["uplift_pct"] - d["ci_low"], d["ci_high"] - d["uplift_pct"]], capsize=3,
               edgecolor="#333333", linewidth=0.5)
    ax.axhline(0, color="#999999", linewidth=0.8)
    ax.set_xticks(x, [BAND_LABEL[b] for b in BANDS])
    ax.set_ylabel("Trips per hour vs matched dry hours (%)")
    ax.set_title("Query 1 - Demand uplift in rain (95% day-bootstrap interval)", fontsize=10)
    ax.legend(frameon=False, fontsize=8)
    add(_save(fig, "q1_demand_uplift.png"))
    add("")

    # ---------------- Query 2: take rate and driver pay ----------------
    add("## Query 2 — In rain, how much of each fare does Lyft keep, and what happens to driver pay?")
    add("")
    add("Users: Pricing and Driver Ops. Same star join; measures `base_fare_sum`, `driver_pay_sum`, "
        "`negative_take_count`, `below_floor_count` (floor from `dim_pay_rule`, Type 2). Take rate = 1 − driver pay "
        "÷ base fare (glossary); a ratio, so it is computed from sums, never averaged.")
    add("")
    rows = []
    for band in BANDS:
        for c in ["Lyft", "Uber"]:
            w = wet[(wet["company"] == c) & (wet["band"] == band)]
            s = _summarize(w)

            def take_gap(x):
                return 100 * ((1 - x["pay"].sum() / x["fare"].sum())
                              - (1 - (x["pay_n"] * x["b_pay_per"]).sum() / (x["fare_n"] * x["b_fare_per"]).sum()))
            lo, hi = _bootstrap(w, take_gap)
            rows.append({"band": BAND_LABEL[band], "company": c,
                         "avg_fare": s["avg_fare"], "expected_fare": s["expected_avg_fare"],
                         "avg_driver_pay": s["avg_pay"], "expected_pay": s["expected_avg_pay"],
                         "take_rate_pct": 100 * s["take_rate"], "expected_take_pct": 100 * s["expected_take_rate"],
                         "take_change_pts": 100 * (s["take_rate"] - s["expected_take_rate"]),
                         "ci_low": lo, "ci_high": hi,
                         "neg_take_pct": 100 * s["neg_share"], "expected_neg_pct": 100 * s["expected_neg_share"],
                         "below_floor_pct": 100 * s["below_share"],
                         "expected_below_pct": 100 * s["expected_below_share"]})
    q2 = pd.DataFrame(rows)
    add(_md(q2, "{:,.2f}"))
    add("")
    add("`expected_*` = the matched dry baseline. `take_change_pts` = percentage-point change in take rate vs that "
        "baseline, with its 95% interval. Below-floor share is an indicator only: TLC assesses minimum pay over "
        "more than one trip.")
    add("")

    fig, axes = plt.subplots(1, 2, figsize=(9, 3.6))
    for ax, (col, exp, title, unit) in zip(axes, [
            ("take_rate_pct", "expected_take_pct", "Take rate", "%"),
            ("avg_driver_pay", "expected_pay", "Average driver pay per trip", "$")]):
        labels, i = [], 0
        for band in BANDS:
            for c in ["Lyft", "Uber"]:
                r = q2[(q2["band"] == BAND_LABEL[band]) & (q2["company"] == c)].iloc[0]
                ax.bar(i - 0.2, r[exp], 0.4, color="#DDDDDD", edgecolor="#888888",
                       label="Matched dry baseline" if i == 0 else None)
                ax.bar(i + 0.2, r[col], 0.4, color=COLORS[c], label=None)
                labels.append(f"{c}\n{SHORT[band]}")
                i += 1
        ax.set_xticks(range(len(labels)), labels, fontsize=8)
        ax.set_title(title, fontsize=10)
        ax.set_ylabel(unit)
    axes[0].legend(frameon=False, fontsize=8, loc="upper left")
    fig.suptitle("Query 2 - Rain vs matched dry hours (grey = baseline, colour = rain)", fontsize=10)
    add(_save(fig, "q2_take_rate_pay.png"))
    add("")

    # ---------------- Query 3: waits ----------------
    add("## Query 3 — Does Lyft still reach riders faster than Uber when it rains, and where does it slip?")
    add("")
    add("Users: Rider Experience. Same star join plus `dim_zone` (pickup borough); measure "
        "`wait_to_arrival_sec_sum ÷ wait_to_arrival_count` (request → driver on scene; outliers and scheduled rides "
        "already blanked in silver).")
    add("")
    rows = []
    for band in BANDS:
        for c in ["Lyft", "Uber"]:
            w = wet[(wet["company"] == c) & (wet["band"] == band)]
            s = _summarize(w)
            lo, hi = _bootstrap(w, lambda x: (x["wait_s"].sum() / x["wait_n"].sum()
                                              - (x["wait_n"] * x["b_wait"]).sum() / x["wait_n"].sum()) / 60)
            rows.append({"band": BAND_LABEL[band], "company": c, "wait_min": s["wait_min"],
                         "expected_wait_min": s["expected_wait_min"],
                         "change_min": s["wait_min"] - s["expected_wait_min"], "ci_low": lo, "ci_high": hi,
                         "change_pct": 100 * (s["wait_min"] / s["expected_wait_min"] - 1)})
    q3 = pd.DataFrame(rows)
    add(_md(q3, "{:,.2f}"))
    add("")

    wet_b = _matched(by_boro[by_boro["company"].isin(["Lyft", "Uber"])], ["company", "zone_group"])
    rows = []
    for (c, boro), w in wet_b.groupby(["company", "zone_group"]):
        if boro in ("Unknown", "N/A", "EWR") or w["wait_n"].sum() < 20000:
            continue
        s = _summarize(w)
        rows.append({"borough": boro, "company": c, "wet_hours": s["wet_hours"],
                     "wait_min": s["wait_min"], "expected_wait_min": s["expected_wait_min"],
                     "change_pct": 100 * (s["wait_min"] / s["expected_wait_min"] - 1)})
    q3b = pd.DataFrame(rows).sort_values(["borough", "company"])
    add("All rain (light + moderate/heavy) by pickup borough:")
    add("")
    add(_md(q3b, "{:,.2f}"))
    add("")

    fig, axes = plt.subplots(1, 2, figsize=(9.5, 3.6), gridspec_kw={"width_ratios": [1, 1.6]})
    ax = axes[0]
    i, labels = 0, []
    for band in BANDS:
        for c in ["Lyft", "Uber"]:
            r = q3[(q3["band"] == BAND_LABEL[band]) & (q3["company"] == c)].iloc[0]
            ax.bar(i - 0.2, r["expected_wait_min"], 0.4, color="#DDDDDD", edgecolor="#888888",
                   label="Matched dry baseline" if i == 0 else None)
            ax.bar(i + 0.2, r["wait_min"], 0.4, color=COLORS[c])
            labels.append(f"{c}\n{SHORT[band]}")
            i += 1
    ax.set_xticks(range(len(labels)), labels, fontsize=8)
    ax.set_ylabel("Minutes, request to driver on scene")
    ax.set_title("Wait to arrival", fontsize=10)
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    ax = axes[1]
    boros = sorted(q3b["borough"].unique())
    x = np.arange(len(boros))
    for j, c in enumerate(["Lyft", "Uber"]):
        d = q3b[q3b["company"] == c].set_index("borough").reindex(boros)
        ax.bar(x + (j - 0.5) * 0.38, d["change_pct"], 0.38, color=COLORS[c], label=c)
    ax.axhline(0, color="#999999", linewidth=0.8)
    ax.set_xticks(x, boros, fontsize=8)
    ax.set_ylabel("Wait vs matched dry hours (%)")
    ax.set_title("All rain, by pickup borough", fontsize=10)
    ax.legend(frameon=False, fontsize=8)
    fig.suptitle("Query 3 - Rider waits in rain", fontsize=10)
    add(_save(fig, "q3_waits.png"))
    add("")

    # ---------------- Findings (numbers filled from the tables above) ----------------
    def g(df, band, c, col):
        return df[(df["band"] == BAND_LABEL[band]) & (df["company"] == c)].iloc[0][col]


    # ---------------- Output 4: Driver Ops - rain pay-gap view ----------------
    add("## Output 4 — Driver Operations: the rain pay-gap view")
    add("")
    add("User: Driver Operations lead. Question: does Uber pay drivers more per minute of trip than Lyft when it "
        "rains, where, and how many trips fall below the TLC minimum? Tables: `fact_zone_hour` (driver_pay_sum, "
        "trip_minutes_sum, below_floor_count) · `dim_service` · `dim_weather_hour` · `dim_zone` · `dim_hour` · "
        "`dim_pay_rule` (through the stored `min_pay_floor`). Pay per trip-minute = driver pay ÷ trip minutes; "
        "there are no driver IDs, so this is never called earnings.")
    add("")
    rows = []
    for band in BANDS:
        for c in ["Lyft", "Uber"]:
            w = wet[(wet["company"] == c) & (wet["band"] == band)]
            s = _summarize(w)
            lo, hi = _bootstrap(w, lambda x: x["pay"].sum() / x["minutes"].sum()
                                - (x["minutes"] * x["b_ppm"]).sum() / x["minutes"].sum())
            rows.append({"band": BAND_LABEL[band], "company": c, "pay_per_min": s["pay_per_min"],
                         "expected_pay_per_min": s["expected_pay_per_min"],
                         "change": s["pay_per_min"] - s["expected_pay_per_min"], "ci_low": lo, "ci_high": hi,
                         "below_floor_pct": 100 * s["below_share"],
                         "expected_below_pct": 100 * s["expected_below_share"]})
    q4 = pd.DataFrame(rows)
    add(_md(q4, "{:,.3f}"))
    add("")
    add("`pay_per_min` in dollars per trip-minute; `change` vs the matched dry baseline with its 95% interval.")
    add("")
    pb = by_boro[by_boro["company"].isin(["Lyft", "Uber"])].copy()
    pb["weather"] = np.where(pb["band"] == "dry", "Dry", "Rain")
    pg = pb.groupby(["zone_group", "company", "weather"])[["pay", "minutes"]].sum().reset_index()
    pg["ppm"] = pg["pay"] / pg["minutes"]
    pv = pg.pivot_table(index="zone_group", columns=["company", "weather"], values="ppm")
    pv = pv[[i in ("Manhattan", "Brooklyn", "Queens", "Bronx", "Staten Island") for i in pv.index]]
    q4b = pd.DataFrame({"borough": pv.index,
                        "Lyft dry": pv[("Lyft", "Dry")].values, "Lyft rain": pv[("Lyft", "Rain")].values,
                        "Uber dry": pv[("Uber", "Dry")].values, "Uber rain": pv[("Uber", "Rain")].values})
    q4b["Uber minus Lyft, rain ($/min)"] = q4b["Uber rain"] - q4b["Lyft rain"]
    add("Driver pay per trip-minute by pickup borough (raw, all rain hours):")
    add("")
    add(_md(q4b, "{:,.3f}"))
    add("")
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    labels, xs = [], []
    for i, r in enumerate(q4.itertuples()):
        band_key = [k for k, v in BAND_LABEL.items() if v == r.band][0]
        ax.bar(i, r.change, 0.6, color=COLORS[r.company],
               yerr=[[r.change - r.ci_low], [r.ci_high - r.change]], capsize=4, ecolor="#555555")
        ax.text(i, (r.ci_high if r.change >= 0 else r.ci_low) + (0.004 if r.change >= 0 else -0.008),
                f"{r.change:+.3f}", ha="center", fontsize=8)
        labels.append(f"{r.company}\n{SHORT[band_key]}")
    ax.axhline(0, color="#999999", linewidth=0.8)
    ax.set_xticks(range(len(labels)), labels, fontsize=8)
    ax.set_ylabel("$ per trip-minute vs matched dry")
    ax.margins(y=0.25)
    ax.set_title("Output 4 - Change in driver pay per trip-minute in rain (95% interval)", fontsize=10)
    add(_save(fig, "q4_pay_per_minute.png"))
    add("")

    # ---------------- Output 5: Rider Experience - wait spike in peak hours ----------------
    add("## Output 5 — Rider Experience: the wait-spike chart by time of day")
    add("")
    add("User: Rider Experience analyst. Question: how much do arrival waits rise in rainy peak hours, Lyft vs "
        "Uber? Tables: `fact_zone_hour` (wait_to_arrival_sec_sum, wait_to_arrival_count) · `dim_hour` (time band) · "
        "`dim_service` · `dim_weather_hour`. All rain (light + moderate/heavy) against matched dry hours.")
    add("")
    rows = []
    for tb in ["Overnight", "AM peak", "Midday", "PM peak", "Evening"]:
        for c in ["Lyft", "Uber"]:
            w = wet[(wet["company"] == c) & (wet["time_band"] == tb)]
            if w["wait_n"].sum() == 0:
                continue
            s = _summarize(w)
            rows.append({"time_band": tb, "company": c, "rain_hours": s["wet_hours"], "wait_min": s["wait_min"],
                         "expected_wait_min": s["expected_wait_min"],
                         "change_pct": 100 * (s["wait_min"] / s["expected_wait_min"] - 1)})
    q5 = pd.DataFrame(rows)
    add(_md(q5, "{:,.2f}"))
    add("")
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    tbs = list(dict.fromkeys(q5["time_band"]))
    x = np.arange(len(tbs))
    for j, c in enumerate(["Lyft", "Uber"]):
        d = q5[q5["company"] == c].set_index("time_band").reindex(tbs)
        ax.bar(x + (j - 0.5) * 0.38, d["change_pct"], 0.38, color=COLORS[c], label=c)
        for xi, v in zip(x, d["change_pct"]):
            ax.text(xi + (j - 0.5) * 0.38, v + 0.5, f"{v:+.0f}%", ha="center", fontsize=8)
    ax.axhline(0, color="#999999", linewidth=0.8)
    ax.set_xticks(x, tbs, fontsize=8)
    ax.set_ylabel("Wait vs matched dry hours (%)")
    ax.legend(frameon=False, fontsize=8)
    ax.set_title("Output 5 - Rain wait spike by time of day", fontsize=10)
    add(_save(fig, "q5_wait_spike_by_time.png"))
    add("")

    # ---------------- Output 6: Pricing - take-rate decomposition ----------------
    add("## Output 6 — Pricing: take-rate decomposition, wet vs dry")
    add("")
    add("User: Pricing manager. Question: what share of each Uber or Lyft fare goes to the driver, what the "
        "platform keeps, and what is passed through (tolls, CBD fee, congestion surcharge, airport fee), in dry and "
        "rainy hours; how many trips are negative-take? Tables: `fact_trip` (atomic, 104M rows) · `dim_service` · "
        "`dim_weather_hour`. Sales tax and the Black Car Fund fee are in the raw HVFHV file but not loaded to the "
        "warehouse, so they are left out here (roadmap).")
    add("")
    add("```sql")
    add(DECOMP_SQL.strip())
    add("```")
    add("")
    q6 = con.sql(DECOMP_SQL).df()
    q6["band"] = q6["band"].map(BAND_LABEL)
    add(_md(q6, "{:,.2f}"))
    add("")
    add("All amounts are averages per trip in dollars. Platform take = base fare − driver pay. Tips go to the "
        "driver on top of driver pay.")
    add("")
    comp = [("driver_pay", "Driver pay", "#4C72B0"), ("platform_take", "Platform take", "#C44E52"),
            ("tolls", "Tolls", "#8C8C8C"), ("cbd_fee", "CBD fee", "#B07AA1"),
            ("congestion_surcharge", "Congestion surcharge", "#76B7B2"), ("airport_fee", "Airport fee", "#EDC948")]
    fig, ax = plt.subplots(figsize=(8, 3.8))
    labels = [f"{r.company}\n{r.band.replace(' rain', '').replace('Moderate/heavy', 'mod/heavy')}" for r in q6.itertuples()]
    bottom = np.zeros(len(q6))
    for col, lab, colr in comp:
        vals = q6[col].fillna(0).values
        ax.bar(range(len(q6)), vals, 0.6, bottom=bottom, color=colr, label=lab)
        bottom += vals
    for i, r in enumerate(q6.itertuples()):
        ax.text(i, bottom[i] + 0.3, f"take {r.take_rate_pct:.1f}%", ha="center", fontsize=8)
    ax.set_xticks(range(len(q6)), labels, fontsize=8)
    ax.set_ylabel("$ per trip (rider charges before tax)")
    ax.set_ylim(0, bottom.max() * 1.12)
    ax.legend(frameon=False, fontsize=7, ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.18))
    ax.set_title("Output 6 - Where each Uber and Lyft fare goes, dry vs rain", fontsize=10)
    add(_save(fig, "q6_take_rate_decomposition.png"))
    add("")

    # ---------------- Output 7 (bonus): who books the yellow cabs ----------------
    add("## Output 7 (bonus) — Head of Marketplace Strategy: who books the yellow cabs?")
    add("")
    add("Question: what share of yellow-taxi trips are booked through Uber or Lyft (Flex Fare, `request_source`), "
        "and does it rise in rain? Tables: `fact_trip` (degenerate `request_source`) · `dim_service` · "
        "`dim_weather_hour`. `request_source` is undocumented by TLC; its values are reported as observed.")
    add("")
    q7 = con.sql(YELLOW_SQL).df()
    q7["band"] = q7["band"].map(BAND_LABEL)
    add(_md(q7, "{:,.2f}"))
    add("")
    mh = "moderate_or_heavy"
    add("## What the outputs say")
    add("")
    add(f"1. **Demand.** In moderate/heavy rain Uber trips run {g(q1, mh, 'Uber', 'uplift_pct'):+.1f}% and Lyft "
        f"{g(q1, mh, 'Lyft', 'uplift_pct'):+.1f}% above comparable dry hours (light rain: Uber "
        f"{g(q1, 'light', 'Uber', 'uplift_pct'):+.1f}%, Lyft {g(q1, 'light', 'Lyft', 'uplift_pct'):+.1f}%). "
        f"Lyft takes {q1s.iloc[1]['lyft_share_of_extra_trips_pct']:.1f}% of the extra Uber+Lyft trips in "
        f"moderate/heavy rain (95% interval {q1s.iloc[1]['ci_low']:.1f}–{q1s.iloc[1]['ci_high']:.1f}%) against a "
        f"normal share of {q1s.iloc[1]['lyft_share_expected_pct']:.1f}%.")
    add(f"2. **Take rate and pay.** In moderate/heavy rain Lyft's take rate is "
        f"{g(q2, mh, 'Lyft', 'take_rate_pct'):.1f}% vs {g(q2, mh, 'Lyft', 'expected_take_pct'):.1f}% expected "
        f"({g(q2, mh, 'Lyft', 'take_change_pts'):+.1f} pts, interval {g(q2, mh, 'Lyft', 'ci_low'):+.1f} to "
        f"{g(q2, mh, 'Lyft', 'ci_high'):+.1f}); Uber's is {g(q2, mh, 'Uber', 'take_rate_pct'):.1f}% vs "
        f"{g(q2, mh, 'Uber', 'expected_take_pct'):.1f}% ({g(q2, mh, 'Uber', 'take_change_pts'):+.1f} pts). "
        f"Lyft's average driver pay is ${g(q2, mh, 'Lyft', 'avg_driver_pay'):.2f} vs "
        f"${g(q2, mh, 'Lyft', 'expected_pay'):.2f} expected; Uber's ${g(q2, mh, 'Uber', 'avg_driver_pay'):.2f} vs "
        f"${g(q2, mh, 'Uber', 'expected_pay'):.2f}.")
    add(f"3. **Waits.** In moderate/heavy rain Lyft riders wait {g(q3, mh, 'Lyft', 'wait_min'):.1f} min "
        f"({g(q3, mh, 'Lyft', 'change_pct'):+.0f}% vs matched dry), Uber riders "
        f"{g(q3, mh, 'Uber', 'wait_min'):.1f} min ({g(q3, mh, 'Uber', 'change_pct'):+.0f}%). "
        + _slower_boroughs(q3b))
    add("")
    def g2(df, band, c, col):
        return df[(df["band"] == BAND_LABEL[band]) & (df["company"] == c)].iloc[0][col]
    q6i = q6.set_index(["company", "band"])
    q7i = q7.set_index("band")
    pk = q5.loc[q5["change_pct"].idxmax()]
    q4b_max = q4b.loc[q4b["Uber minus Lyft, rain ($/min)"].idxmax()]
    add(f"4. **Pay per trip-minute.** In moderate/heavy rain Uber pays ${g2(q4, mh, 'Uber', 'pay_per_min'):.3f} per "
        f"trip-minute vs ${g2(q4, mh, 'Uber', 'expected_pay_per_min'):.3f} expected ({g2(q4, mh, 'Uber', 'change'):+.3f}); "
        f"Lyft ${g2(q4, mh, 'Lyft', 'pay_per_min'):.3f} vs ${g2(q4, mh, 'Lyft', 'expected_pay_per_min'):.3f} "
        f"({g2(q4, mh, 'Lyft', 'change'):+.3f}). The Uber-over-Lyft gap in rain is widest in {q4b_max['borough']} "
        f"(${q4b_max['Uber minus Lyft, rain ($/min)']:.3f} per minute).")
    add(f"5. **Wait spikes.** The largest rain spike is {pk['company']} in the {pk['time_band']} "
        f"({pk['change_pct']:+.0f}% vs matched dry hours).")
    ld, lm = q6i.loc[("Lyft", "Dry")], q6i.loc[("Lyft", "Moderate/heavy rain")]
    ud, um = q6i.loc[("Uber", "Dry")], q6i.loc[("Uber", "Moderate/heavy rain")]
    add(f"6. **Where the fare goes.** In moderate/heavy rain Lyft keeps ${lm['platform_take']:.2f} per trip "
        f"(dry ${ld['platform_take']:.2f}) while its driver pay falls to ${lm['driver_pay']:.2f} (dry "
        f"${ld['driver_pay']:.2f}); Uber keeps ${um['platform_take']:.2f} (dry ${ud['platform_take']:.2f}). "
        f"Negative-take trips: Uber {ud['negative_take_pct']:.1f}% dry, Lyft {ld['negative_take_pct']:.1f}%. "
        "Raw averages per trip, not matched by hour.")
    add(f"7. **Yellow cabs booked by app.** {q7i.loc['Dry', 'app_booked_pct']:.1f}% of yellow trips in dry hours "
        f"are app-booked Flex Fare trips, {q7i.loc['Moderate/heavy rain', 'app_booked_pct']:.1f}% in moderate/heavy rain; "
        f"Lyft books {q7i.loc['Dry', 'lyft_share_of_uber_lyft_bookings_pct']:.1f}% of the Uber + Lyft bookings in dry hours "
        f"and {q7i.loc['Moderate/heavy rain', 'lyft_share_of_uber_lyft_bookings_pct']:.1f}% in moderate/heavy rain.")
    add("")
    add("Caveats: one weather station (Central Park) stands for the whole city; 50 moderate/heavy hours on few days, "
        "so intervals are wide; fares are pre-tax base fares, take rate is not profit; the window is one summer.")
    add("")
    REPORT.write_text("\n".join(out))
    return REPORT
