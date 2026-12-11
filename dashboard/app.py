"""Winning Bad Weather - live Streamlit dashboard on the local DuckDB warehouse.

    ./.venv/bin/streamlit run dashboard/app.py          (or double-click "Open Dashboard.command")

Built for Lyft's NYC Marketplace teams. The page answers one question first (who wins the rainy hours?), then lets
each department drill into its own mart. Every number is a SQL query against the gold star schema in
data/warehouse.duckdb (fact_zone_hour + conformed dimensions, and the mart_* schemas), re-run when a filter
changes. Each query opens the file read-only and closes it, so `python3 run.py refresh` can write a new batch while
the dashboard runs.
"""
import json
import re
import sys
from datetime import date
from pathlib import Path

import altair as alt
import duckdb
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config, export_dashboard  # noqa: E402
from pipeline import cloud_db  # noqa: E402

cloud_db.ensure()  # online copy: builds the warehouse from cloud_data/ on first start

st.set_page_config(page_title="Winning Bad Weather", page_icon="🌧️", layout="wide",
                   initial_sidebar_state="collapsed")
st.markdown("""<style>
.block-container {padding-top: 2.2rem; padding-bottom: 2rem; max-width: 1500px;}
h1 {font-size: 2.6rem !important; margin-bottom: 0 !important;}
.headline {border-left: 5px solid #FF00BF; background: #FFF4FC; padding: .75rem 1rem; border-radius: 4px;
           font-size: 1.06rem; line-height: 1.45; margin: .6rem 0 1rem 0;}
.src {color: #777; font-size: .82rem; margin-top: -.4rem;}
div[data-testid="stMetricValue"] {font-size: 1.9rem;}
</style>""", unsafe_allow_html=True)

COMPANIES = ["Lyft", "Uber", "Yellow taxi"]
COLORS = {"Lyft": "#FF00BF", "Uber": "#222222", "Yellow taxi": "#E0A800", "Dry": "#A8A8A2", "Rain": "#FF00BF"}
BANDS = ["dry", "light", "moderate_or_heavy"]
BAND_LABEL = {"dry": "Dry", "light": "Light rain", "moderate_or_heavy": "Moderate/heavy"}
BORO_ORDER = ["Manhattan", "Brooklyn", "Queens", "Bronx", "Staten Island"]
ALL_BOROUGHS = BORO_ORDER + ["EWR", "Outside NYC", "Unknown"]
TIME_BANDS = ["Overnight", "AM peak", "Midday", "PM peak", "Evening"]
MIN_RAIN_TRIPS = 2000  # a zone needs this many Uber + Lyft trips in rain hours before its share change is shown


# ---------------------------------------------------------------- data access
def q(sql, params=None):
    """Open the warehouse read-only for one query and close it, so a refresh can write while the dashboard runs."""
    with duckdb.connect(str(config.DB_PATH), read_only=True) as con:
        return con.execute(sql, params or []).df()


VERSION = config.DB_PATH.stat().st_mtime  # changes whenever a new batch is written; used to refresh caches

BOROUGH_SQL = "CASE WHEN z.borough = 'N/A' THEN 'Outside NYC' ELSE coalesce(z.borough, 'Unknown') END"
BASE_SQL = f"""
SELECT w.hour_local, w.rain_band_analysis AS rain, w.precip_mm, d.full_date,
       h.time_band, f.hour_key AS hour_of_day, s.company,
       {BOROUGH_SQL} AS borough, z.zone_key, z.zone_name,
       f.trip_count, f.base_fare_sum, f.base_fare_count, f.driver_pay_sum, f.driver_pay_count,
       f.negative_take_count, f.below_floor_count, f.floor_trip_count, f.trip_minutes_sum,
       f.wait_to_arrival_sec_sum, f.wait_to_arrival_count
FROM gold.fact_zone_hour f
JOIN gold.dim_weather_hour w USING (weather_hour_key)
JOIN gold.dim_date d USING (date_key)
JOIN gold.dim_hour h USING (hour_key)
JOIN gold.dim_service s USING (service_key)
JOIN gold.dim_zone z ON z.zone_key = f.pu_zone_key
WHERE w.weather_hour_key > 0
  AND s.company IN (SELECT unnest($companies))
  AND d.full_date BETWEEN $start AND $end
  AND h.time_band IN (SELECT unnest($time_bands))
  AND {BOROUGH_SQL} IN (SELECT unnest($boroughs))
"""
SUMS = """sum(trip_count) AS trips, sum(base_fare_sum) AS fare, sum(base_fare_count) AS fare_n,
          sum(driver_pay_sum) AS pay, sum(driver_pay_count) AS pay_n, sum(negative_take_count) AS neg,
          sum(below_floor_count) AS below, sum(floor_trip_count) AS floor_n, sum(trip_minutes_sum) AS minutes,
          sum(wait_to_arrival_sec_sum) AS wait_s, sum(wait_to_arrival_count) AS wait_n"""


def rates(df):
    """Rates from sums: ratios are never averaged."""
    df = df.copy()
    for c in ["trips", "fare", "fare_n", "pay", "pay_n", "neg", "below", "floor_n", "minutes", "wait_s", "wait_n"]:
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    hv = df["pay_n"] > 0
    df["take_rate"] = (100 * (1 - df["pay"] / df["fare"])).where(hv)
    df["avg_pay"] = (df["pay"] / df["pay_n"]).where(hv)
    df["neg_share"] = (100 * df["neg"] / df["pay_n"]).where(hv)
    df["wait_min"] = (df["wait_s"] / df["wait_n"] / 60).where(df["wait_n"] > 0)
    if "hours" in df:
        df["trips_per_hour"] = df["trips"] / df["hours"]
    return df


@st.cache_data(show_spinner=False)
def agg(dims, params, version, hours_by=None, where=""):
    """Grouped sums + rates over the filtered base. hours_by: dims for a trips-per-hour denominator."""
    params = {k: list(v) if isinstance(v, tuple) else v for k, v in params}
    df = q(f"WITH base AS ({BASE_SQL}) SELECT {', '.join(dims)}, {SUMS} FROM base {where} GROUP BY ALL", params)
    if hours_by is not None:
        hb = ", ".join(hours_by)
        hrs = q(f"WITH base AS ({BASE_SQL}) SELECT {hb}, count(DISTINCT hour_local) AS hours FROM base {where} "
                f"GROUP BY ALL", params)
        df = df.merge(hrs, on=hours_by)
    return rates(df)


@st.cache_data(show_spinner=False)
def mart(sql, params, version):
    return q(sql, {k: list(v) if isinstance(v, tuple) else v for k, v in params})


@st.cache_data(show_spinner="Comparing every rain hour with matched dry hours (about 20 seconds after a new batch)...")
def matched_effects(version):
    """Rain vs matched dry hours for the whole window (docs/dashboard/matched.json when it is current)."""
    saved = ROOT / "docs" / "dashboard" / "matched.json"
    if saved.exists() and saved.stat().st_mtime >= config.DB_PATH.stat().st_mtime:
        return pd.DataFrame(json.loads(saved.read_text())["rows"])
    with duckdb.connect(str(config.DB_PATH), read_only=True) as con:
        return pd.DataFrame(export_dashboard._matched_rows(con))


@st.cache_data
def window(version):
    d = q("SELECT min(d.full_date) AS a, max(d.full_date) AS b FROM gold.fact_zone_hour f JOIN gold.dim_date d USING (date_key)")
    return pd.Timestamp(d["a"].iloc[0]).date(), pd.Timestamp(d["b"].iloc[0]).date()


@st.cache_data
def pipeline_status(version):
    built = q("SELECT max(built_at) AS t FROM control.gold_build")["t"].iloc[0]
    loaded = q("""SELECT source, count(*) AS months, max(period) AS latest, sum(row_count) AS rows
                  FROM control.load_control WHERE role = 'window' AND status = 'loaded'
                    AND source IN ('fhvhv', 'yellow', 'green', 'fhv') GROUP BY 1 ORDER BY rows DESC""")
    waiting = q("""SELECT source || ' ' || period AS f FROM control.load_control
                   WHERE role = 'window' AND status = 'not_published' ORDER BY 1""")["f"].tolist()
    registry = q("""SELECT department, schema_name || '.' || main_view AS mart, snowflake_role AS role,
                           sees_driver_pay, purpose FROM control.mart_registry ORDER BY department""")
    report = ROOT / "docs" / "DQ_REPORT.md"
    tests = re.search(r"\*\*(\d+) passed, (\d+) warnings?, (\d+) failures?\*\* out of (\d+)", report.read_text()) \
        if report.exists() else None
    return built, loaded, waiting, registry, (tests.groups() if tests else None)


# ---------------------------------------------------------------- helpers
def lyft_share(df, by):
    p = df[df["company"].isin(["Lyft", "Uber"])].pivot_table(index=by, columns="company", values="trips",
                                                              aggfunc="sum").reset_index()
    if "Lyft" not in p or "Uber" not in p:
        return pd.DataFrame(columns=by + ["lyft_share"])
    p["lyft_share"] = 100 * p["Lyft"] / (p["Lyft"] + p["Uber"])
    return p


def pick(df, col, **where):
    d = df
    for k, v in where.items():
        d = d[d[k] == v]
    return d[col].iloc[0] if len(d) and pd.notna(d[col].iloc[0]) else None


def short(n):
    return "—" if n is None else (f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}K" if n >= 1e4 else f"{n:,.0f}")


def palette(keys):
    dom = [k for k in COLORS if k in keys]
    return alt.Scale(domain=dom, range=[COLORS[k] for k in dom])


def grouped_bars(df, x, y, color, title, y_title, fmt, x_order=None, colors=None, height=280):
    colors = colors or COLORS
    dom = [c for c in colors if c in set(df[color])]
    base = alt.Chart(df, title=title).encode(
        x=alt.X(f"{x}:N", sort=x_order, title=None, axis=alt.Axis(labelAngle=0, labelLimit=0)),
        xOffset=alt.XOffset(f"{color}:N", sort=dom),
        y=alt.Y(f"{y}:Q", title=y_title),
        color=alt.Color(f"{color}:N", scale=alt.Scale(domain=dom, range=[colors[c] for c in dom]),
                        legend=alt.Legend(title=None, orient="top")),
        tooltip=[alt.Tooltip(f"{x}:N"), alt.Tooltip(f"{color}:N"), alt.Tooltip(f"{y}:Q", format=fmt)])
    return (base.mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
            + base.mark_text(dy=-6, fontSize=11).encode(text=alt.Text(f"{y}:Q", format=fmt), color=alt.value("#444"))
            ).properties(height=height)


def forest(m, metric, title, fmt):
    d = m[(m["metric"] == metric) & (m["company"].isin(["Lyft", "Uber"]))].copy()
    d["row"] = d["company"] + " · " + d["band"].map({"Light rain": "light", "Moderate/heavy rain": "mod/heavy"})
    order = list(d.sort_values(["band", "company"], ascending=[False, True])["row"])
    enc = dict(y=alt.Y("row:N", sort=order, title=None, axis=alt.Axis(labelLimit=0)),
               color=alt.Color("company:N", scale=palette(set(d["company"])), legend=None))
    tips = [alt.Tooltip("company:N"), alt.Tooltip("band:N"), alt.Tooltip("value:Q", format=fmt, title="change"),
            alt.Tooltip("ci_low:Q", format=fmt, title="95% low"), alt.Tooltip("ci_high:Q", format=fmt, title="95% high")]
    rule = alt.Chart(d).mark_rule(strokeWidth=2).encode(x=alt.X("ci_low:Q", title=None), x2="ci_high:Q", **enc)
    dot = alt.Chart(d).mark_point(filled=True, size=90).encode(x="value:Q", tooltip=tips, **enc)
    label = alt.Chart(d).mark_text(align="left", dx=8, fontSize=11, color="#444").encode(
        x="ci_high:Q", y=alt.Y("row:N", sort=order), text=alt.Text("value:Q", format=fmt))
    zero = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(strokeDash=[4, 4], color="#999").encode(x="x:Q")
    return (zero + rule + dot + label).properties(title=title, height=46 * len(d) + 10)


# ---------------------------------------------------------------- header + headline
built, loaded, waiting, registry, tests = pipeline_status(VERSION)
first_day, last_day = window(VERSION)
st.title("Winning Bad Weather")
st.markdown(f"<div class='src'>Lyft vs Uber in New York's rainy hours · for Lyft's NYC Marketplace teams "
            f"(Pricing, Driver Ops, Rider Experience, Finance) · TLC trips + NOAA Central Park weather, "
            f"{first_day:%b %d} – {last_day:%b %d, %Y} · gold layer built {pd.Timestamp(built):%b %d, %Y}</div>",
            unsafe_allow_html=True)

m = matched_effects(VERSION)


def mv(company, metric, field="value", band="Moderate/heavy rain"):
    r = m[(m["band"] == band) & (m["company"] == company) & (m["metric"] == metric)]
    return r[field].iloc[0] if len(r) else float("nan")


st.markdown(
    f"<div class='headline'><b>Uber wins the rain.</b> In moderate or heavy rain Lyft takes only "
    f"<b>{mv('Lyft', 'Share of extra trips'):.1f}%</b> of the extra rides against its usual "
    f"<b>{mv('Lyft', 'Share of extra trips', 'expected'):.1f}%</b> share. It keeps "
    f"<b>{mv('Lyft', 'Take rate change'):+.1f} points</b> more of each fare by paying drivers "
    f"<b>${-mv('Lyft', 'Driver pay change'):.2f}</b> less a trip, while its riders wait "
    f"<b>{mv('Lyft', 'Wait change'):+.1f} min</b> longer (Uber {mv('Uber', 'Wait change'):+.1f} min). "
    f"<span style='color:#777'>Matched comparison: each rain hour against dry hours of the same month, clock hour "
    f"and day type.</span></div>", unsafe_allow_html=True)

# ---------------------------------------------------------------- filters
f1, f2, f3, f4 = st.columns([2.9, 3.1, 2, 2])
companies = f1.multiselect("Companies", COMPANIES, COMPANIES)
days = f2.slider("Days", min_value=first_day, max_value=last_day, value=(first_day, last_day), format="YYYY-MM-DD")
boroughs = f3.multiselect("Pickup borough", BORO_ORDER, placeholder="All boroughs")
time_bands = f4.multiselect("Time of day", TIME_BANDS, placeholder="All day")
if not companies:
    st.warning("Pick at least one company.")
    st.stop()
P = {"companies": companies, "start": days[0], "end": days[1],
     "time_bands": time_bands or TIME_BANDS, "boroughs": boroughs or ALL_BOROUGHS}
PK = tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in P.items())  # hashable for the cache
months_in = [x.strftime("%B") for x in pd.period_range(days[0], days[1], freq="M")]

# ---------------------------------------------------------------- KPIs
band = agg(["company", "rain"], PK, VERSION, hours_by=["rain"])
allw = agg(["company"], PK, VERSION)
hv_band = band[band["company"].isin(["Lyft", "Uber"])]
dry_tph = hv_band[hv_band["rain"] == "dry"]["trips"].sum() / max(hv_band[hv_band["rain"] == "dry"]["hours"].max(), 1)
wet = hv_band[hv_band["rain"] == "moderate_or_heavy"]
wet_tph = wet["trips"].sum() / wet["hours"].max() if len(wet) else None
share = lyft_share(band, ["rain"]).set_index("rain")["lyft_share"] if len(band) else pd.Series(dtype=float)
share_all = lyft_share(allw.assign(k=1), ["k"])["lyft_share"]

zw = agg(["zone_key", "zone_name", "borough", "company", "CASE WHEN rain = 'dry' THEN 'Dry' ELSE 'Rain' END AS weather"],
         PK, VERSION, where="WHERE company IN ('Lyft', 'Uber') AND zone_key > 0")
zs = lyft_share(zw, ["zone_key", "zone_name", "borough", "weather"])
zones = pd.DataFrame()
if len(zs):
    zones = zs.pivot_table(index=["zone_key", "zone_name", "borough"], columns="weather",
                           values=["lyft_share", "Lyft", "Uber"]).reset_index()
    zones.columns = ["_".join(c).strip("_") for c in zones.columns]
    if "lyft_share_Rain" in zones:
        zones["rain_trips"] = zones["Lyft_Rain"].fillna(0) + zones["Uber_Rain"].fillna(0)
        zones["change"] = zones["lyft_share_Rain"] - zones["lyft_share_Dry"]
        zones.loc[zones["rain_trips"] < MIN_RAIN_TRIPS, "change"] = None
    else:
        zones = pd.DataFrame()

k1, k2, k3, k4, k5 = st.columns(5)
hv_trips = allw[allw["company"].isin(["Lyft", "Uber"])]["trips"].sum()
k1.metric("Uber + Lyft trips", short(hv_trips) if hv_trips else "—",
          None if not wet_tph or not dry_tph else f"{100 * (wet_tph / dry_tph - 1):+.1f}% per hour in heavy rain",
          border=True, help="Trips per hour in moderate/heavy-rain hours vs dry hours, in your filters")
d_share = share.get("moderate_or_heavy") - share.get("dry") if {"moderate_or_heavy", "dry"} <= set(share.index) else None
k2.metric("Lyft share of ride-hail", f"{share_all.iloc[0]:.1f}%" if len(share_all) else "—",
          None if d_share is None else f"{d_share:+.1f} pts in heavy rain", border=True,
          help="Lyft trips ÷ (Lyft + Uber trips)")
for col, label, key, unit, inverse in [(k3, "Lyft take rate", "take_rate", "pts", False),
                                        (k4, "Lyft wait for driver", "wait_min", "min", True)]:
    v, vd, vr = (pick(allw, key, company="Lyft"), pick(band, key, company="Lyft", rain="dry"),
                 pick(band, key, company="Lyft", rain="moderate_or_heavy"))
    shown = "—" if v is None else (f"{v:.1f}%" if key == "take_rate" else f"{v:.2f} min")
    delta = None if vd is None or vr is None else (f"{vr - vd:+.1f} pts in heavy rain" if key == "take_rate"
                                                   else f"{vr - vd:+.2f} min in heavy rain")
    col.metric(label, shown, delta, delta_color="inverse" if inverse else "off", border=True)
worst = zones.dropna(subset=["change"]).sort_values("change").head(1) if len(zones) else pd.DataFrame()
k5.metric("Lyft's weakest zone in rain", worst["zone_name"].iloc[0] if len(worst) else "—",
          f"{worst['change'].iloc[0]:+.1f} pts share" if len(worst) else None, border=True,
          help=f"Largest fall in Lyft share, rain vs dry, among zones with ≥ {MIN_RAIN_TRIPS:,} Uber + Lyft rain trips")
st.caption("Card changes compare moderate/heavy-rain hours with dry hours inside your filters. The headline and the "
           "'compared fairly' charts use the matched comparison over the whole window.")

# ---------------------------------------------------------------- trend + map
left, right = st.columns([3, 2])
with left:
    st.markdown("**Daily trips by company** · rain per day below")
    daily = agg(["full_date", "company"], PK, VERSION)
    rain = q("""SELECT hour_local::DATE AS full_date, sum(precip_mm) AS rain_mm FROM gold.dim_weather_hour
                WHERE weather_hour_key > 0 AND hour_local::DATE BETWEEN $start AND $end GROUP BY 1""",
             {"start": days[0], "end": days[1]})
    xs = alt.X("full_date:T", title=None, scale=alt.Scale(domain=[str(days[0]), str(days[1])]))
    area = alt.Chart(daily).mark_area(opacity=0.85, line=True).encode(
        x=xs, y=alt.Y("trips:Q", stack=True, title="trips per day", axis=alt.Axis(format="~s")),
        color=alt.Color("company:N", scale=palette(set(daily["company"])), legend=alt.Legend(title=None, orient="top")),
        order=alt.Order("company:N", sort="descending"),
        tooltip=["full_date:T", "company:N", alt.Tooltip("trips:Q", format=",.0f")]).properties(height=260)
    strip = alt.Chart(rain).mark_bar(color="#4C72B0", opacity=0.75).encode(
        x=xs, y=alt.Y("rain_mm:Q", title="rain mm", axis=alt.Axis(tickCount=2)),
        tooltip=["full_date:T", alt.Tooltip("rain_mm:Q", format=".1f")]).properties(height=70)
    st.altair_chart(alt.vconcat(area, strip, spacing=4).resolve_scale(x="shared").configure_view(stroke=None)
                    .properties(), use_container_width=True)

with right:
    st.markdown(f"**Where Lyft wins or loses share in rain** · zones with ≥ {MIN_RAIN_TRIPS:,} rain trips")
    stats = zones[["zone_key", "zone_name", "lyft_share_Dry", "lyft_share_Rain", "change", "rain_trips"]].rename(
        columns={"lyft_share_Dry": "dry", "lyft_share_Rain": "wet"}).round(1) if len(zones) else \
        pd.DataFrame(columns=["zone_key", "zone_name", "dry", "wet", "change", "rain_trips"])
    # Boundaries come from dashboard/static/taxi_zones.geojson (served by Streamlit), joined to the stats by zone key.
    geo = alt.Data(url="app/static/taxi_zones.geojson", format=alt.DataFormat(type="json", property="features"))
    look = alt.LookupData(data=stats, key="zone_key", fields=["dry", "wet", "change", "rain_trips"])
    tips = [alt.Tooltip("properties.zone:N", title="Zone"), alt.Tooltip("properties.borough:N", title="Borough"),
            alt.Tooltip("dry:Q", title="Lyft share dry %"), alt.Tooltip("wet:Q", title="Lyft share rain %"),
            alt.Tooltip("change:Q", title="Change (pts)"),
            alt.Tooltip("rain_trips:Q", title="Uber+Lyft rain trips", format=",")]
    base_map = alt.Chart(geo).transform_filter("datum.properties.zone_key != 1").transform_lookup(
        lookup="properties.zone_key", from_=look).mark_geoshape(fill="#E9E9E6", stroke="white", strokeWidth=0.4
    ).encode(tooltip=tips)
    hot = alt.Chart(geo).transform_filter("datum.properties.zone_key != 1").transform_lookup(
        lookup="properties.zone_key", from_=look).transform_filter("isValid(datum.change)").mark_geoshape(
        stroke="white", strokeWidth=0.4).encode(
        color=alt.Color("change:Q", title="Lyft share change in rain (pts)",
                        scale=alt.Scale(domain=[-3, 0, 3], range=["#1F1F1F", "#F4F4F2", "#FF00BF"], clamp=True),
                        legend=alt.Legend(orient="bottom", gradientLength=240, titleFontWeight="normal")),
        tooltip=tips)
    mp = (base_map + hot).project(type="mercator").properties(width=600, height=470)
    st.altair_chart(mp.configure_view(stroke=None), use_container_width=False)

# ---------------------------------------------------------------- matched effects
st.subheader("The rain effect, compared fairly")
st.caption("Each rain hour against dry hours of the same month, clock hour and day type. Whiskers are 95% intervals "
           "from resampling rainy days. Whole window: there are too few rain hours to split further.")
c1, c2 = st.columns(2)
c1.altair_chart(forest(m, "Demand change", "Trips: change vs matched dry hours (%)", "+.1f"), use_container_width=True)
c2.altair_chart(forest(m, "Take rate change", "Take rate: change (points)", "+.1f"), use_container_width=True)
with st.expander("Driver pay and wait"):
    c3, c4 = st.columns(2)
    c3.altair_chart(forest(m, "Driver pay change", "Driver pay per trip: change ($)", "+.2f"), use_container_width=True)
    c4.altair_chart(forest(m, "Wait change", "Wait for driver: change (min)", "+.2f"), use_container_width=True)

# ---------------------------------------------------------------- department marts
st.subheader("Each department's view")
st.caption("Every tab reads its department's own mart schema over the same gold star, so a number means the same thing "
           "in every tab. Company, borough and time-of-day filters apply; the day filter applies by month.")
MP = {"companies": companies, "boroughs": [b if b != "Outside NYC" else "N/A" for b in P["boroughs"]],
      "time_bands": P["time_bands"], "months": months_in}
MPK = tuple((k, tuple(v)) for k, v in MP.items())
MART_WHERE = """WHERE company IN (SELECT unnest($companies)) AND borough IN (SELECT unnest($boroughs))
                AND time_band IN (SELECT unnest($time_bands)) AND month_name IN (SELECT unnest($months))"""


def source_line(schema):
    r = registry[registry["mart"].str.startswith(schema + ".")]
    if len(r):
        r = r.iloc[0]
        st.markdown(f"<div class='src'>Reads <code>{r['mart']}</code> · role <code>{r['role']}</code> · "
                    f"{'sees driver pay' if r['sees_driver_pay'] else 'no fare or pay columns'}</div>",
                    unsafe_allow_html=True)


tabs = st.tabs(["Pricing", "Driver Operations", "Rider Experience", "Finance", "Data & pipeline", "Ask in SQL"])
order = [BAND_LABEL[b] for b in BANDS]

with tabs[0]:
    source_line("mart_pricing")
    pr = mart(f"""SELECT company, rain_band_analysis AS rain,
                         100 * (1 - sum(driver_pay) / sum(base_fare)) AS take_rate,
                         100 * sum(negative_take_trips) / sum(paid_trips) AS neg_share
                  FROM mart_pricing.v_take_rate {MART_WHERE} GROUP BY ALL""", MPK, VERSION)
    pr["weather"] = pr["rain"].map(BAND_LABEL)
    c1, c2 = st.columns(2)
    c1.altair_chart(grouped_bars(pr, "weather", "take_rate", "company", "Take rate by weather",
                                 "% of base fare kept", ".1f", order), use_container_width=True)
    c2.altair_chart(grouped_bars(pr, "weather", "neg_share", "company", "Trips where the driver earns more than the fare",
                                 "% of trips", ".1f", order), use_container_width=True)
    st.caption("Take rate = 1 − driver pay ÷ base fare (before tolls, taxes and tips). It is not profit.")

with tabs[1]:
    source_line("mart_driver_ops")
    dr = mart(f"""SELECT company, rain_band_analysis AS rain, sum(driver_pay) / sum(trip_minutes) AS per_min,
                         100 * sum(below_floor_trips) / sum(floor_checked_trips) AS below_floor
                  FROM mart_driver_ops.v_driver_pay {MART_WHERE} GROUP BY ALL""", MPK, VERSION)
    dr["weather"] = dr["rain"].map(BAND_LABEL)
    c1, c2 = st.columns(2)
    c1.altair_chart(grouped_bars(dr, "weather", "per_min", "company", "Driver pay per trip-minute", "$ per minute",
                                 "$.3f", order), use_container_width=True)
    c2.altair_chart(grouped_bars(dr, "weather", "below_floor", "company", "Trips below the TLC per-trip pay formula",
                                 "% of trips", ".1f", order), use_container_width=True)
    st.caption("Below floor is an indicator only: TLC assesses minimum pay over many trips, not one.")

with tabs[2]:
    source_line("mart_rider_experience")
    rx = mart(f"""SELECT company, time_band, CASE WHEN rain_band_analysis = 'dry' THEN 'Dry' ELSE 'Rain' END AS weather,
                         sum(wait_seconds) / sum(trips_with_wait) / 60 AS wait_min
                  FROM mart_rider_experience.v_waits {MART_WHERE} GROUP BY ALL""", MPK, VERSION)
    rx["series"] = rx["company"] + " · " + rx["weather"]
    pal = {"Lyft · Dry": "#FFB3EC", "Lyft · Rain": COLORS["Lyft"], "Uber · Dry": "#B5B5B5", "Uber · Rain": COLORS["Uber"]}
    rb = mart(f"""SELECT company, CASE WHEN borough = 'N/A' THEN 'Outside NYC' ELSE borough END AS borough,
                         CASE WHEN rain_band_analysis = 'dry' THEN 'Dry' ELSE 'Rain' END AS weather,
                         sum(wait_seconds) / sum(trips_with_wait) / 60 AS wait_min
                  FROM mart_rider_experience.v_waits {MART_WHERE} GROUP BY ALL""", MPK, VERSION)
    rb = rb[rb["borough"].isin(BORO_ORDER[:4])]
    rb["series"] = rb["company"] + " · " + rb["weather"]
    c1, c2 = st.columns(2)
    c1.altair_chart(grouped_bars(rx, "time_band", "wait_min", "series", "Wait for driver by time of day", "minutes",
                                 ".1f", TIME_BANDS, colors=pal), use_container_width=True)
    c2.altair_chart(grouped_bars(rb, "borough", "wait_min", "series", "Wait for driver by borough", "minutes", ".1f",
                                 BORO_ORDER[:4], colors=pal), use_container_width=True)

with tabs[3]:
    source_line("mart_finance")
    fi = mart("""SELECT month_name AS month, company, sum(trips) AS trips, sum(gross_base_fare) AS gross_fare,
                        sum(driver_pay) AS driver_pay, sum(platform_take) AS platform_take,
                        100 * (1 - sum(driver_pay) / sum(gross_base_fare)) AS take_rate_pct
                 FROM mart_finance.v_monthly_economics
                 WHERE company IN (SELECT unnest($companies)) AND month_name IN (SELECT unnest($months))
                 GROUP BY ALL""", (("companies", tuple(companies)), ("months", tuple(months_in))), VERSION)
    mo = ["June", "July", "August", "September"]
    fi["take_m"] = fi["platform_take"] / 1e6
    for c in ["gross_fare", "driver_pay", "platform_take"]:
        fi[c] = fi[c] / 1e6
    c1, c2 = st.columns([3, 2])
    c1.altair_chart(grouped_bars(fi, "month", "take_m", "company", "Platform take per month (base fare − driver pay)",
                                 "$ million", "$.1f", mo), use_container_width=True)
    c2.dataframe(fi.sort_values(["company", "month"], key=lambda s: s.map({x: i for i, x in enumerate(mo)}) if s.name == "month" else s)
                 [["month", "company", "trips", "gross_fare", "driver_pay", "platform_take", "take_rate_pct"]],
                 hide_index=True, use_container_width=True, height=330, column_config={
                     "trips": st.column_config.NumberColumn(format="localized"),
                     "gross_fare": st.column_config.NumberColumn("base fare $M", format="$%.1f"),
                     "driver_pay": st.column_config.NumberColumn("driver pay $M", format="$%.1f"),
                     "platform_take": st.column_config.NumberColumn("platform take $M", format="$%.1f"),
                     "take_rate_pct": st.column_config.NumberColumn("take rate %", format="%.1f")})
    st.caption("Monthly totals ignore the borough and time-of-day filters (the finance mart is monthly).")

with tabs[4]:
    a, b, c, d = st.columns(4)
    a.metric("Trip rows loaded", short(float(loaded["rows"].sum())) if len(loaded) else "—", border=True,
             help="Source rows loaded for the window, all four TLC sources")
    if tests:
        passed, warns, fails, total = (int(x) for x in tests)
        b.metric("Data-quality tests", f"{total - fails} of {total} pass", f"{warns} warning: a TLC file not yet published" if warns else None, delta_color="off",
                 border=True)
    c.metric("Gold layer built", f"{pd.Timestamp(built):%b %d, %Y}", border=True)
    d.metric("Waiting on TLC", ", ".join(waiting) if waiting else "Nothing", border=True)
    st.markdown("**Department marts:** one schema per department over the same gold star (`control.mart_registry`)")
    st.dataframe(registry, hide_index=True, use_container_width=True)
    st.markdown("**Loaded files** (`control.load_control`)")
    st.dataframe(loaded, hide_index=True, use_container_width=True,
                 column_config={"rows": st.column_config.NumberColumn(format="localized")})
    st.caption("Layers: raw files → bronze (as delivered) → silver (cleaned, conformed) → gold (two facts, eight conformed "
               "dimensions) → department marts. A new month: `python3 run.py refresh`, then press Reload.")
    if st.button("Reload data"):
        st.cache_data.clear()
        st.rerun()

with tabs[5]:
    if cloud_db.is_cloud():
        st.info("Online copy: the warehouse here holds every gold dimension, `gold.fact_zone_hour` (all 104M trips, "
                "summed by zone and hour) and the department marts. `gold.fact_trip` (one row per trip, 9 GB) is "
                "only in the full warehouse, so it is empty here.")
    st.caption("Read-only SQL on the warehouse: `gold.fact_zone_hour`, `gold.fact_trip` (104M rows: add filters), "
               "`gold.dim_*`, views `gold.v_zone_hour`, `gold.v_lyft_share_by_rain`, and the four `mart_*` schemas.")
    examples = {
        "Lyft share by rain band": "SELECT * FROM gold.v_lyft_share_by_rain ORDER BY 1",
        "Pricing mart: take rate by weather": "SELECT company, rain_band_analysis,\n"
            "       round(100 * (1 - sum(driver_pay) / sum(base_fare)), 2) AS take_rate_pct\n"
            "FROM mart_pricing.v_take_rate GROUP BY ALL ORDER BY 1, 2",
        "Busiest Lyft pickup zones in heavy rain": "SELECT zone_name, borough, sum(trip_count) AS trips\n"
            "FROM gold.v_zone_hour WHERE company = 'Lyft' AND rain_band = 'heavy'\nGROUP BY ALL ORDER BY trips DESC LIMIT 20",
        "Who owns which mart": "SELECT * FROM control.mart_registry",
    }
    pick_ex = st.selectbox("Start from an example", list(examples))
    sql = st.text_area("SQL", examples[pick_ex], height=150)
    if st.button("Run query", type="primary"):
        st.session_state.pop("sql_result", None)
        st.session_state.pop("sql_error", None)
        if not re.match(r"^\s*(select|with|from|describe|summarize|show)\b", sql, re.I):
            st.session_state["sql_error"] = "Only read queries (SELECT, WITH, FROM, DESCRIBE, SUMMARIZE, SHOW) are allowed."
        else:
            try:
                st.session_state["sql_result"] = q(sql)
            except Exception as e:  # show DuckDB's message
                st.session_state["sql_error"] = str(e)
    if "sql_error" in st.session_state:
        st.error(st.session_state["sql_error"])
    if "sql_result" in st.session_state:
        res = st.session_state["sql_result"]
        st.dataframe(res, use_container_width=True, hide_index=True)
        st.download_button("Download result (CSV)", res.to_csv(index=False), "query_result.csv", "text/csv")
