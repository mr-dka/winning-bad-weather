"""D3 diagrams, generated from the warehouse catalog so they cannot drift from the tables.

  docs/d3/data_flow.dot    Stage -> NDS -> DDS data-flow (staging) diagram, with control tables and consumers
  docs/d3/star_schema.dot  gold star schema: both facts, eight dimensions, every column, keys and joins
  docs/d3/staging_erd.dot  staging (NDS) layer: silver.trips, silver.weather_hour and the control tables, with keys

If Graphviz (`dot`) is installed, each .dot is also rendered to .svg and .png; otherwise render with
`dot -Tpng docs/d3/star_schema.dot -o docs/d3/star_schema.png` (brew install graphviz).
"""
import html
import shutil
import subprocess

from . import config

OUT_DIR = config.ROOT / "docs" / "d3"

# Foreign-key column on a fact -> dimension table. dim_zone is role-played (pickup and dropoff).
FK_TO_DIM = {
    "date_key": "dim_date",
    "hour_key": "dim_hour",
    "pu_zone_key": "dim_zone",
    "do_zone_key": "dim_zone",
    "service_key": "dim_service",
    "rate_code_key": "dim_rate_code",
    "payment_type_key": "dim_payment_type",
    "weather_hour_key": "dim_weather_hour",
    "pay_rule_key": "dim_pay_rule",
}
DIM_PK = {"dim_zone": "zone_key", **{d: k for k, d in FK_TO_DIM.items() if d != "dim_zone"}}
DIM_SCD = {
    "dim_date": "static", "dim_hour": "static", "dim_rate_code": "static", "dim_payment_type": "static",
    "dim_zone": "SCD Type 1", "dim_weather_hour": "SCD Type 1",
    "dim_service": "SCD Type 2", "dim_pay_rule": "SCD Type 2",
}
DEGENERATE = {"source_period", "dispatching_base_num", "request_source"}
FACT_GRAIN = {
    "fact_trip": "grain: one row per completed trip",
    "fact_zone_hour": "grain: service x pickup zone x local pickup hour",
}

FACT_COLOR, DIM_COLOR, SCD2_COLOR = "#FDE2E4", "#E3F2FD", "#FFF3CD"


def _columns(con, table, schema="gold"):
    return con.sql(f"""SELECT column_name, data_type FROM information_schema.columns
                       WHERE table_schema = '{schema}' AND table_name = '{table}'
                       ORDER BY ordinal_position""").fetchall()


def _row_count(con, table):
    return con.sql(f"SELECT count(*) FROM gold.{table}").fetchone()[0]


def _table_label(name, cols, color, subtitle, pk=None, fact=False):
    e = html.escape
    rows = [f'<TR><TD BGCOLOR="{color}" COLSPAN="2"><B>{e(name)}</B></TD></TR>',
            f'<TR><TD COLSPAN="2" ALIGN="LEFT"><FONT POINT-SIZE="9"><I>{e(subtitle)}</I></FONT></TD></TR>']
    for col, typ in cols:
        if fact and col in FK_TO_DIM:
            tag = "FK"
        elif col == pk:
            tag = "PK"
        elif fact and col in DEGENERATE:
            tag = "DD"
        else:
            tag = ""
        text = f"<B>{e(col)}</B>" if tag else e(col)
        tag_txt = f" <FONT COLOR='#666666'>[{tag}]</FONT>" if tag else ""
        rows.append(f'<TR><TD ALIGN="LEFT" PORT="{e(col)}">{text}{tag_txt}</TD>'
                    f'<TD ALIGN="LEFT"><FONT COLOR="#666666" POINT-SIZE="9">{e(typ.lower())}</FONT></TD></TR>')
    return ('<<TABLE BORDER="0" CELLBORDER="1" CELLSPACING="0" CELLPADDING="3">' + "".join(rows) + "</TABLE>>")


def star_schema_dot(con):
    lines = ["digraph star_schema {",
             '  graph [rankdir=LR, splines=true, nodesep=0.35, ranksep=1.4, fontname="Helvetica", '
             'label="Gold (DDS) star schema - Winning Bad Weather warehouse\\n'
             'PK primary key, FK foreign key, DD degenerate dimension. Key 0 = unknown member, -1 = not applicable.",'
             ' labelloc=t, fontsize=14];',
             '  node [shape=plaintext, fontname="Helvetica", fontsize=10];',
             '  edge [color="#555555", arrowhead=crow, arrowtail=none, dir=back, fontname="Helvetica", fontsize=9];']
    dims = sorted(set(FK_TO_DIM.values()))
    for d in dims:
        scd = DIM_SCD[d]
        color = SCD2_COLOR if scd == "SCD Type 2" else DIM_COLOR
        sub = f"{scd} - {_row_count(con, d):,} rows"
        lines.append(f"  {d} [label={_table_label(d, _columns(con, d), color, sub, pk=DIM_PK[d])}];")
    for f in ("fact_trip", "fact_zone_hour"):
        sub = f"{FACT_GRAIN[f]} - {_row_count(con, f):,} rows"
        lines.append(f"  {f} [label={_table_label(f, _columns(con, f), FACT_COLOR, sub, fact=True)}];")
    # Dimensions on the left and right of the facts.
    left = ["dim_date", "dim_hour", "dim_weather_hour", "dim_service"]
    right = ["dim_zone", "dim_pay_rule", "dim_rate_code", "dim_payment_type"]
    lines.append("  { rank=same; " + "; ".join(left) + "; }")
    lines.append("  { rank=same; fact_trip; fact_zone_hour; }")
    lines.append("  { rank=same; " + "; ".join(right) + "; }")
    for f in ("fact_trip", "fact_zone_hour"):
        fact_cols = {c for c, _ in _columns(con, f)}
        for fk, d in FK_TO_DIM.items():
            if fk not in fact_cols:
                continue
            pk = DIM_PK[d]
            role = {"pu_zone_key": "pickup", "do_zone_key": "dropoff"}.get(fk, "")
            label = f', label="{role}"' if role else ""
            style = ', style=dashed' if f == "fact_zone_hour" else ""
            if d in left:   # dimension -> fact, many end (crow's foot) at the fact
                lines.append(f'  {d}:"{pk}":e -> {f}:"{fk}":w [dir=forward, arrowhead=crow{label}{style}];')
            else:           # drawn fact -> dimension so the dimension sits to the right; crow still at the fact
                lines.append(f'  {f}:"{fk}":e -> {d}:"{pk}":w [dir=back, arrowtail=crow{label}{style}];')
    lines.append('  fact_trip -> fact_zone_hour [style=bold, color="#B00020", dir=forward, arrowhead=normal, '
                 'label="aggregated from\\n(per month)", fontcolor="#B00020"];')
    lines.append("}")
    return "\n".join(lines)


def data_flow_dot(con):
    counts = {r[0]: r[1] for r in con.sql("""
        SELECT source, sum(row_count) FROM control.load_control
        WHERE role = 'window' AND status = 'loaded' GROUP BY 1""").fetchall()}
    fact_rows = _row_count(con, "fact_trip")

    def n(src):
        return f"{counts.get(src, 0):,} rows"

    return f"""digraph data_flow {{
  graph [rankdir=LR, fontname="Helvetica", nodesep=0.3, ranksep=0.7, compound=true,
         label="Data flow (staging) diagram - Stage -> NDS -> DDS, monthly batch (python3 run.py ...)", labelloc=t,
         fontsize=14];
  node [shape=box, style="rounded,filled", fillcolor="#FFFFFF", fontname="Helvetica", fontsize=10];
  edge [color="#555555", fontname="Helvetica", fontsize=9];

  subgraph cluster_src {{
    label="Source systems (public HTTPS)"; style="rounded,filled"; fillcolor="#F5F5F5"; color="#BBBBBB";
    src_fhvhv  [label="TLC HVFHV (Uber, Lyft)\\nmonthly Parquet\\n{n('fhvhv')}"];
    src_yellow [label="TLC yellow taxi\\nmonthly Parquet\\n{n('yellow')}"];
    src_green  [label="TLC green taxi\\nmonthly Parquet\\n{n('green')}"];
    src_fhv    [label="TLC FHV other bases\\nmonthly Parquet\\n{n('fhv')} (Sep not published)"];
    src_zone   [label="TLC taxi zone lookup\\nstatic CSV, 265 zones"];
    src_wx     [label="NOAA GHCNh Central Park\\nyearly PSV, updated daily\\n{counts.get('weather', 0):,} reports"];
  }}

  subgraph cluster_stage {{
    label="Stage  (raw files + schema bronze)"; style="rounded,filled"; fillcolor="#EFEBE9"; color="#A1887F";
    extract [label="extract.py\\nHEAD check: ETag, size\\nskip unchanged / not_published", shape=component];
    raw     [label="data/raw/\\nfiles exactly as published\\nSHA-256 per file", shape=folder];
    archive [label="data/raw/_archive/\\nreplaced versions", shape=folder];
    contract[label="data contract\\n(sql/01_contract.sql)\\nmissing required column -> quarantine", shape=diamond,
             fillcolor="#FFF3CD"];
    bronze  [label="bronze views\\nover files that passed", shape=cylinder];
  }}

  subgraph cluster_nds {{
    label="NDS  (schema silver - normalized, typed, flagged)"; style="rounded,filled"; fillcolor="#E8F5E9";
    color="#81C784";
    s_trips [label="silver.trips\\none conformed trip table, 4 sources\\nexclude_reason + warning flags", shape=cylinder];
    s_wx    [label="silver.weather_hour\\n1 row per local hour\\nlatest FM15 precip (MERGE)", shape=cylinder];
    s_rec   [label="reconciliation_silver\\nsource = silver = kept + excluded", shape=note];
  }}

  subgraph cluster_dds {{
    label="DDS  (schema gold - Kimball star)"; style="rounded,filled"; fillcolor="#E3F2FD"; color="#64B5F6";
    dims   [label="8 dimensions (MERGE)\\ndate, hour, zone, service (SCD2),\\nrate code, payment type,\\nweather hour, pay rule (SCD2)",
            shape=cylinder];
    f_trip [label="fact_trip\\n{fact_rows:,} rows\\n1 row per completed trip", shape=cylinder, fillcolor="#FDE2E4"];
    f_zh   [label="fact_zone_hour\\nservice x zone x hour\\n(built from fact_trip)", shape=cylinder, fillcolor="#FDE2E4"];
    views  [label="metric views\\nv_metrics_by_rain\\nv_lyft_share_by_rain", shape=note];
    g_rec  [label="reconciliation_gold\\nsilver kept = fact_trip = zone_hour", shape=note];
  }}

  subgraph cluster_ctl {{
    label="Control  (operational + technical metadata)"; style="rounded,filled"; fillcolor="#FFF8E1";
    color="#FFB300";
    ctl [label="load_control | load_log | schema_inventory\\nschema_contract | contract_results\\nsilver_build | gold_build (rule fingerprints)",
         shape=note];
  }}

  subgraph cluster_use {{
    label="Consumers"; style="rounded,filled"; fillcolor="#F3E5F5"; color="#BA68C8";
    dq   [label="42 DQ tests\\n(run.py test)", shape=component];
    ui   [label="DuckDB UI\\n(explore.py, read-only)"];
    md   [label="MotherDuck\\nwinning_bad_weather.gold\\n(dims, fact_zone_hour, views)"];
    marts[label="Pricing | Driver Ops | Rider Experience\\n(dependent marts / D6 queries)"];
  }}

  {{src_fhvhv src_yellow src_green src_fhv src_zone src_wx}} -> extract;
  extract -> raw [label="download\\nif new or restated"];
  raw -> archive [label="restated file:\\nold copy moved", style=dashed];
  raw -> contract;
  contract -> bronze [label="pass"];
  bronze -> s_trips [label="type, conform,\\nflag, de-duplicate"];
  bronze -> s_wx [label="UTC -> New York,\\nlatest FM15"];
  s_trips -> s_rec [style=dotted, arrowhead=none];
  s_trips -> dims [label="dimensions first"];
  s_wx -> dims;
  dims -> f_trip [label="surrogate keys,\\nunknown member = 0"];
  s_trips -> f_trip [label="kept rows only"];
  f_trip -> f_zh [label="aggregate"];
  f_zh -> views;
  f_trip -> g_rec [style=dotted, arrowhead=none];
  extract -> ctl [style=dashed, color="#FFB300"];
  contract -> ctl [style=dashed, color="#FFB300"];
  s_trips -> ctl [style=dashed, color="#FFB300"];
  f_trip -> ctl [style=dashed, color="#FFB300"];
  views -> marts;
  f_trip -> dq [style=dashed];
  f_trip -> ui [style=dashed];
  views -> md [label="sql/90_publish_motherduck.sql"];
}}"""


STAGING = [  # (schema, table, primary key columns, subtitle)
    ("silver", "trips", [],
     "NDS: one conformed row per source trip, all four sources; no trip ID, so no PK; rebuilt per (source, source_period)"),
    ("silver", "weather_hour", ["hour_local"], "NDS: one row per local hour (latest FM15 precipitation)"),
    ("control", "load_control", ["source", "period"], "current state of every source file (load control)"),
    ("control", "load_log", ["load_id"], "append-only history of every load attempt"),
    ("control", "schema_inventory", ["source", "period", "column_name"], "columns seen in each landed file"),
    ("control", "schema_contract", ["source", "column_name"], "data contract: required columns per source"),
    ("control", "contract_results", ["source", "period", "column_name"], "each file checked against the contract"),
    ("control", "silver_build", ["source", "period"], "which bronze file and rule version built each month"),
    ("control", "gold_build", ["source", "period"], "which silver build each gold month came from"),
]
STAGING_LINKS = [  # child -> parent on (source, period), drawn as dashed logical references
    ("trips", "source_period", "load_control", "period"),
    ("load_log", "period", "load_control", "period"),
    ("schema_inventory", "period", "load_control", "period"),
    ("contract_results", "period", "load_control", "period"),
    ("silver_build", "period", "load_control", "period"),
    ("gold_build", "period", "silver_build", "period"),
    ("contract_results", "column_name", "schema_contract", "column_name"),
]


def staging_erd_dot(con):
    e = html.escape
    rows_of = {t: con.sql(f"SELECT count(*) FROM {s}.{t}").fetchone()[0] for s, t, _, _ in STAGING}
    lines = ["digraph staging_erd {",
             '  graph [rankdir=LR, nodesep=0.4, ranksep=1.0, fontname="Helvetica", fontsize=14, labelloc=t, '
             'label="Staging layer (NDS, schema silver) and load control (schema control)\n'
             'PK primary key; dashed arrows = logical references on (source, period). Raw files sit in Stage as bronze views."];',
             '  node [shape=plaintext, fontname="Helvetica", fontsize=10];',
             '  edge [color="#777777", style=dashed, arrowhead=crow, fontname="Helvetica", fontsize=9];']
    for schema, table, pk, sub in STAGING:
        color = "#E8F5E9" if schema == "silver" else "#FFF8E1"
        cols = _columns(con, table, schema)
        if table == "trips":  # keep the ERD readable: show the key, trip and flag columns, note the rest
            keep = {"source", "source_period", "service_code", "dispatching_base_num", "request_source",
                    "pickup_ts", "dropoff_ts", "request_ts", "on_scene_ts", "pu_zone_id", "do_zone_id",
                    "trip_miles", "trip_minutes", "base_fare", "driver_pay", "cbd_congestion_fee",
                    "exclude_reason", "warn_zone_unknown", "warn_wait_outlier", "warn_negative_take"}
            hidden = len([c for c, _ in cols if c not in keep])
            cols = [(c, t) for c, t in cols if c in keep]
        else:
            hidden = 0
        body = [f'<TR><TD BGCOLOR="{color}" COLSPAN="2"><B>{e(schema)}.{e(table)}</B></TD></TR>',
                f'<TR><TD COLSPAN="2" ALIGN="LEFT"><FONT POINT-SIZE="9"><I>{e(sub)} - {rows_of[table]:,} rows</I></FONT></TD></TR>']
        for c, t in cols:
            part = table == "trips" and c in ("source", "source_period")
            tag = (" <FONT COLOR='#666666'>[PK]</FONT>" if c in pk
                   else " <FONT COLOR='#666666'>[partition]</FONT>" if part else "")
            name = f"<B>{e(c)}</B>" if (c in pk or part) else e(c)
            body.append(f'<TR><TD ALIGN="LEFT" PORT="{e(c)}">{name}{tag}</TD>'
                        f'<TD ALIGN="LEFT"><FONT COLOR="#666666" POINT-SIZE="9">{e(t.lower())}</FONT></TD></TR>')
        if hidden:
            body.append(f'<TR><TD COLSPAN="2" ALIGN="LEFT"><FONT POINT-SIZE="9"><I>+ {hidden} more measure and flag '
                        'columns (see sql/10_silver_tables.sql)</I></FONT></TD></TR>')
        label = '<<TABLE BORDER="0" CELLBORDER="1" CELLSPACING="0" CELLPADDING="3">' + "".join(body) + "</TABLE>>"
        lines.append(f"  {table} [label={label}];")
    lines.append("  { rank=same; trips; weather_hour; }")
    lines.append("  { rank=same; load_control; schema_contract; }")
    for child, ccol, parent, pcol in STAGING_LINKS:
        lines.append(f'  {parent}:"{pcol}" -> {child}:"{ccol}" [dir=back, arrowtail=crow, arrowhead=none];')
    lines.append("}")
    return "\n".join(lines)


def build(con):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    written = []
    for name, fn in (("data_flow", data_flow_dot), ("star_schema", star_schema_dot),
                     ("staging_erd", staging_erd_dot)):
        path = OUT_DIR / f"{name}.dot"
        path.write_text(fn(con))
        written.append(path)
        if shutil.which("dot"):
            for fmt in ("svg", "png"):
                extra = ["-Gdpi=150"] if fmt == "png" else []
                subprocess.run(["dot", f"-T{fmt}", *extra, str(path), "-o", str(path.with_suffix(f'.{fmt}'))],
                               check=True)
    return written
