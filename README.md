# Winning Bad Weather — NYC Ride-hail & Weather Warehouse

MBA 667B course project (Fall 2026). Client: Lyft NYC Marketplace Strategy.
Question: *When rain sends NYC ride demand up, does Lyft or Uber pick up more of those extra trips — and is Lyft paying drivers enough, reaching riders fast enough, and how much of each fare is it keeping?*

Window: June – September 2026 (latest TLC month published at build time).

## Architecture

| Layer | What it holds | Where |
|---|---|---|
| Bronze | Source files exactly as published, exposed as views | `data/raw/`, schema `bronze` |
| Silver | Typed, cleaned, flagged trips; weather by local hour | schema `silver` |
| Gold | Star schema for analysis | schema `gold` |
| Control | Load control, load log, schema inventory | schema `control` |

Engine: DuckDB (file `data/warehouse.duckdb`). Python handles downloading and orchestration; transformations are SQL in `sql/`.

## Setup

```bash
cd ~/Desktop/"UD Sem"/Warehousing/nyc-rideshare-warehouse
git init
python3 -m pip install --user -r requirements.txt
```

## Running

```bash
python3 run.py check        # feasibility: Lyft vs Uber take rate read directly from the remote file
python3 run.py init         # schemas + control tables
python3 run.py reference    # taxi zone lookup + NOAA Central Park hourly weather
python3 run.py load --sources green --periods 2026-06 2026-07   # start small
python3 run.py load --sources fhvhv --periods 2026-08 2026-09   # ~0.5 GB per month
python3 run.py load         # everything in the window
python3 run.py silver       # clean trips + hourly weather, then reconciliation; only changed months rebuild (--force for all)
python3 run.py gold         # star schema: dimensions (MERGE) + fact_trip + fact_zone_hour, then reconciliation
python3 run.py test         # 42 data-quality tests -> docs/DQ_REPORT.md (fails if any error-level test fails)
python3 run.py profile      # D2 evidence pack -> docs/D2_EVIDENCE.md + charts in docs/d2/
python3 run.py docs         # source-to-target mapping -> docs/SOURCE_TO_TARGET.md, generated from the code
python3 run.py diagrams     # D3 data-flow + star schema -> docs/d3/ (.dot; .svg/.png if Graphviz is installed)
python3 run.py analyze      # D6 three example queries, matched rain-vs-dry comparison -> docs/D6_ANALYSIS.md + docs/d6/
python3 run.py export       # dashboard / MotherDuck Dive files -> docs/dashboard/ (hourly cube, zones, matched rain effects)
python3 explore.py          # browse the warehouse in DuckDB's UI at http://localhost:4213 (stop before run.py)
                            # to publish gold to MotherDuck: sign in inside the UI, then run sql/90_publish_motherduck.sql
python3 run.py drift-proof  # green Dec 2024 vs Jan 2025: the month cbd_congestion_fee appears
python3 run.py status       # what is loaded, every load attempt, schema drift, data-contract results
```

## Live dashboard (Streamlit)

**Open online (no install):** https://claude.ai/artifact/Djx3E1cFhPBmkiuSjHYVdo. It is a snapshot of the gold layer with the same filters, KPI cards, charts, zone map and department tabs; the SQL tab needs the live warehouse.

```bash
python3 -m venv .venv && source .venv/bin/activate     # once
pip install -r requirements.txt                        # once: adds streamlit + altair
streamlit run dashboard/app.py                         # opens http://localhost:8501 (keep the Terminal open)
```

Or double-click **Open Dashboard.command**. Every number is a read-only SQL query on `data/warehouse.duckdb`, re-run
when a filter changes (companies, days, pickup borough, time of day). One page, built for a business reader:

1. **Headline**: the answer first (who wins rainy hours, at what take rate, pay and wait), from the matched comparison.
2. **KPI cards**: Uber + Lyft trips, Lyft share, take rate and wait, each with its heavy-rain change, plus Lyft's
   weakest zone in rain.
3. **Daily trips by company** with daily rain underneath, and a **zone map** of where Lyft gains or loses share in
   rain (TLC zone boundaries in `dashboard/static/taxi_zones.geojson`, no internet map tiles needed).
4. **The rain effect, compared fairly**: changes against matched dry hours with 95% intervals.
5. **Each department's view**: one tab per mart (`mart_pricing`, `mart_driver_ops`, `mart_rider_experience`,
   `mart_finance`), each naming the mart and role it reads; a **Data & pipeline** tab (tests, loads, mart registry);
   and a read-only **SQL** tab. Screenshots: `docs/dashboard/screenshots/`.

**A new batch** (TLC publishes a month, or restates one):

```bash
python3 run.py refresh      # reference + load + silver + gold (changed months only) + 49 tests + dashboard files
```

Then press **Reload data** in the dashboard, or change any filter. The dashboard can stay open: each query opens the
warehouse and closes it again. Close `explore.py` first, though, since the DuckDB UI keeps the file open. A new month
appears in the Months filter by itself once it is in `config.WINDOW` (`pipeline/config.py`); the rain comparison
recomputes after each new batch (~20 s, or instantly from `docs/dashboard/matched.json` after `refresh`).

Design decisions (grain, dimensions, weather rule, data-quality rules, corrections log): `docs/DESIGN.md`.

Raw files are never overwritten: a republished file's previous version moves to `data/raw/_archive/`.
A file missing a required column (see `sql/01_contract.sql`) is quarantined and kept out of the warehouse.

Every load is idempotent. Re-running `load` will:

- skip a file whose ETag is unchanged (`unchanged`)
- reload a file TLC has republished with new content (`restated`)
- record a month that isn't out yet (`not_published`) and pick it up on a later run — this is how the late September FHV file arrives as an incremental load

## Department marts (hub-and-spoke)

The shared core (silver + the gold star schema) is the hub. Each Lyft department gets its own schema of
views over gold, defined in `sql/25_marts.sql` and rebuilt on every run:

| Schema | View | For |
|---|---|---|
| `mart_pricing` | `v_take_rate` | Pricing: take rate and negative-take share by rain band, borough, time band |
| `mart_driver_ops` | `v_driver_pay` | Driver Ops: pay per trip-minute, below-floor share |
| `mart_rider_experience` | `v_waits` | Rider Experience: request-to-arrival wait |
| `mart_finance` | `v_monthly_economics` | Finance (example second department): monthly unit economics |

A new department is added as a new schema in `sql/25_marts.sql`; all marts share the conformed dimensions.

Every mart reads the **same** hub (same facts, conformed dimensions and definitions) through its **own** schema.
`control.mart_registry` records each department's schema, its Snowflake role and whether it may see driver pay.
`python3 run.py marts` prints the registry and shows each mart adding up to the same Uber + Lyft trips as gold
(83,163,370), and take rate computed from the Pricing and Finance marts giving the same answer (Lyft 24.39%,
Uber 22.33%). Five tests in `python3 run.py test` enforce this: four mart-to-gold reconciliations and "every mart
schema is registered"; a sixth checks the Rider Experience mart exposes no fare or pay columns.

## The two fact tables

| Table | Grain | Built by | Rows |
|---|---|---|---|
| `gold.fact_trip` | one completed trip, any service | `sql/22_gold_fact_trip.sql`: silver rows kept by the D2 rules, every dimension key looked up (unknown = 0, n/a = -1) | 104,165,643 |
| `gold.fact_zone_hour` | one service x pickup zone x local hour | `sql/23_gold_fact_zone_hour.sql`: `GROUP BY` over `fact_trip` for the same source-month | 2,204,715 |

`pipeline/build_gold.py` loads both in **one transaction per source-month**: delete that month from both tables,
insert `fact_trip`, then rebuild `fact_zone_hour` from it, then record the build in `control.gold_build`. A failure
rolls both back, so the two tables can never disagree. The test "fact_zone_hour totals = fact_trip totals" checks
trips, base fare and driver pay match. Dashboards and marts read the small aggregate; trip-level questions read
`fact_trip`.

## Platform

Built locally on **DuckDB 1.4** (one file, `data/warehouse.duckdb`, schemas `bronze`, `silver`, `gold`, `control`
and four `mart_*`), with raw files in `data/raw/`, Python (`run.py`, `pipeline/`) for extraction and orchestration,
and Streamlit for the dashboard. The production design is the same layout on **Apache Iceberg tables in S3 with
Snowflake** for compute, roles and masking: `sql/91_snowflake_setup.sql` (not run by the local build) creates the
separate load and analyst warehouses, the schemas, the Iceberg fact tables, one role per department with grants
to gold and its own mart only, a driver-pay masking policy and the weekly refresh task.
