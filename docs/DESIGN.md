# Design v2 — Winning Bad Weather warehouse

Source of truth for D3 (modeling), D4 (platform) and D5 (ETL). Supersedes sections 7.3, 9 and Appendix C of the
September playbook PDF. Changes come from an external review on Nov 17, 2026, checked against our own loaded data.

## 1. Where the build stands (Nov 17, 2026)

| Source | Months loaded | Rows |
|---|---|---|
| HVFHV (Uber HV0003, Lyft HV0005) | Jun–Sep 2026 | 83,178,278 |
| Yellow taxi | Jun–Sep 2026 | 14,580,117 |
| FHV (other bases) | Jun–Aug 2026 (Sep not published) | 6,418,931 |
| Green taxi | Jun–Sep 2026 | 172,778 |
| Taxi zone lookup | static | 265 |
| NOAA GHCNh Central Park | 2026 to date | 83,028 reports |
| Drift fixtures (profiling only) | green Dec 2024, Jan 2025 | 102,320 |

Load sequence actually performed and logged in `control.load_log`:
1. Initial load, Jun–Aug, all four trip sources.
2. Incremental load, Sep: yellow, green, HVFHV loaded; FHV logged `not_published`.
3. Re-run of the whole window: every file `unchanged`, FHV Sep still `not_published`.
4. (Incidental) a run with the network blocked: every file logged `failed`, nothing already loaded was touched.

Feasibility result (Sep 2026, read straight from the remote file):

| | Trips | Avg fare | Avg driver pay | Take rate | Negative-take share |
|---|---|---|---|---|---|
| Uber | 15,412,555 | $28.98 | $22.68 | 21.7% | 21.9% |
| Lyft | 5,575,126 | $27.41 | $20.84 | 24.0% | 5.8% |

## 2. Layers in the course's vocabulary (Session 4)

| Our name | Course term | Contents | Form |
|---|---|---|---|
| raw files + `bronze` | Stage | Files exactly as published; views over files that passed the contract | Parquet/CSV/PSV + views |
| `silver` | NDS (normalized data store, "Inmon-like") | Typed, conformed, flagged trips; one weather row per local hour | Tables |
| `gold` | DDS (dimensional data store, "Kimball-like") | Star schema | Tables |
| `control` | Operational + technical metadata | load_control, load_log, schema_inventory, schema_contract, contract_results | Tables |

Data-flow architecture: **NDS + DDS**. Not a lakehouse: there is no open table format (Iceberg/Delta/DuckLake);
that is roadmap.

## 3. Facts and grain

**`gold.fact_trip` (atomic fact)**
> One row per completed trip, as reported by TLC, for every service (Uber, Lyft, yellow, green, FHV), June–September 2026.

**`gold.fact_zone_hour` (aggregate fact, built from `fact_trip` only, for speed)**
> One row per service, per pickup zone, per local pickup hour.

Weather is **not** part of either grain. With one station, the hour determines the weather; `dim_weather_hour` is a
dimension the hour points to. Weather is not its own fact table because it has one row per hour and is only ever
used to slice trips (it is descriptive context, not a business process being measured).

Measures on `fact_trip` (sparse: blank where a source does not report it):

| Measure | Sources | Note |
|---|---|---|
| trip_count (=1) | all | |
| trip_miles, trip_minutes | all but FHV miles | |
| base_fare | HVFHV `base_passenger_fare`, taxi `fare_amount` | not comparable across industries; never mix in one ratio |
| driver_pay | HVFHV | |
| tips, tolls, cbd_congestion_fee | taxi + HVFHV | fee kept NULL where not applicable, 0 where not charged |
| wait_to_arrival_sec | HVFHV | request → on_scene (platform performance) |
| wait_curb_sec | HVFHV | on_scene → pickup (rider walking out) |
| min_pay_floor | HVFHV | from `dim_pay_rule` × miles/minutes |
| is_negative_take, is_below_floor | HVFHV | 0/1 flags, summable |

`fact_zone_hour` stores only sums and matching counts (e.g. `driver_pay_sum` with `driver_pay_trip_count`), so an
average over an HVFHV-only measure is never divided by taxi trips. Ratios such as take rate are computed at query time.

## 4. Dimensions

| Dimension | Key | Grain | SCD | Unknown member (key 0) |
|---|---|---|---|---|
| `dim_date` | date_key (yyyymmdd) | day | static | — |
| `dim_hour` | hour_key (0–23) | hour of day, with time band (AM peak, PM peak, night…) | static | — |
| `dim_zone` | zone_key (= LocationID) | taxi zone; borough → service zone → zone; `is_airport`, `is_crz_approx` | Type 1 (name corrections) | "Zone not in lookup" (264, NULL); 265 "Outside of NYC" is a real member because it sets the out-of-town pay rate |
| `dim_service` | service_key | industry → company (Uber, Lyft, Yellow, Green, FHV other) | Type 2 (license validity dates; 1900-01-01 / 9999-12-31 = before / beyond the warehouse) | "Unknown service" |
| `dim_rate_code` | rate_code_key (= RatecodeID) | taxi rate code | static | 0 "Unknown", −1 "Not applicable – app-dispatched" |
| `dim_payment_type` | payment_type_key (= TLC code + 1, since TLC uses 0 for Flex Fare) | taxi payment type, `is_app_priced` | static | 0 "Unknown", −1 "Not applicable – app-dispatched" |
| `dim_weather_hour` | weather_hour_key (yyyymmddhh local) | one row per local hour | Type 1 (late corrections) | "Weather not observed" |
| `dim_pay_rule` | pay_rule_key | TLC minimum-pay rate set × vehicle class (WAV / non-WAV) × area (in-town / out-of-town) | **Type 2** | 0 "Unknown", −1 "Not applicable – not HVFHV" |

Key convention on every dimension: **0 = unknown** (value missing or not in the reference list), **−1 = not
applicable** (the source never reports it). Juno and Via are left out: neither has trips in the window and their
license end dates could not be verified.

`dim_zone` is role-played on `fact_trip` as pickup zone and dropoff zone. `fact_zone_hour` carries pickup zone only.

`is_crz_approx`: the Congestion Relief Zone (Manhattan at and below 60th St) does not align with taxi zones, so it is
derived from the data: zones where ≥ 95% of yellow-taxi pickups carry a CBD fee. Documented as an approximation.

### Bus matrix

| Fact | date | hour | pickup zone | dropoff zone | service | rate code | payment type | weather hour | pay rule |
|---|---|---|---|---|---|---|---|---|---|
| fact_trip | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| fact_zone_hour | ✓ | ✓ | ✓ | | ✓ | | | ✓ | |

The three users' views (Pricing, Driver Ops, Rider Experience) are dependent data marts over these conformed dimensions.

### dim_pay_rule history and the Session 6 Exercise 5 question

"Is an annual rate change really a dimension attribute?" Answer for D3: the rate is a property of the *rule in force*,
not of the trip, and it changes on dates set by the regulator, so it is modeled as a Type 2 dimension that each
HVFHV trip joins to by pickup date and WAV status. Its value is used to compute a measure (`min_pay_floor`) at load time.

TLC sets a pre-utilization factor and divides it by a utilization rate (per-minute: 58% until the 2025 rule, then
53.3%; per-mile: 58%, then 68.5%). Checked against the rule text (`driver_pay_rules_6_6_25.pdf`, adopted June 25, 2025)
and Notice 26-03 on Nov 17, 2026:

| Version | Effective | Non-WAV per mile / per min | How it was derived | Status |
|---|---|---|---|---|
| Pre-2025-rule | 2025-03-01 → day before the 2025 rule took effect | ≈ $1.361 / ≈ $0.606 (WAV ≈ $1.760/mi) | mile: $0.850 is "7.7% above" the March 2024 factor → $0.789 ÷ 58%; minute: $0.351 ÷ 58% | derived; per-mile only changed in 2025 via the new rule |
| 2025 rule | rule effective date (not stated in the rule PDF; reported as 2025-08-01) → 2026-02-28 | $1.241 / $0.659 (WAV $1.549/mi) | $0.850 ÷ 68.5%; $0.351 ÷ 53.3% | confirmed: matches Notice 26-03 ÷ 1.0336 |
| March 2026 inflation update | 2026-03-01 → open | $1.283 / $0.681 (WAV $1.601/mi, WAV per minute $0.681) | Notice 26-03, CPI-W +3.36% | confirmed |
| March 2026, out-of-town (trip ends in zone 265) | 2026-03-01 → open | $1.757 / $0.725 (WAV $2.193/mi) | Notice 26-03 | confirmed |

The external review's pre-August figure of $1.414/mile ($0.820 ÷ 58%) is not supported by the rule text. Only the March
2026 row applies to trips in the window.

Only the March 2026 row applies inside the window; that is stated openly. Out-of-town rates (amended Sept 22, 2025)
are rows of their own.

## 5. Weather rule (silver)

Profiled facts (Jun–Sep 2026, Central Park):
- 2,928 of 2,928 hours have at least one report (completeness 100%).
- Precipitation comes only on FM15 (routine, ~:51 past the hour) and FM16 (special) reports. Values are
  **accumulations since the last routine report**, so specials repeat rain already counted (e.g. Jul 6 01:09–01:51 UTC:
  0.3, 0.8, 0.8, 0.8 mm; true hour total 0.8 mm).
- Some hours have two FM15 reports (corrections).

Rule: per UTC hour, take the **latest FM15** precipitation; hours with reports but no FM15 precipitation are dry (0).
Convert UTC → America/New_York (whole window is EDT, UTC−4). Temperature: average of the hour's reports.

Rain bands (NWS, mm/hr) and the hours actually observed:

| Band | Hours |
|---|---|
| dry / trace (0) | 2,695 |
| light (< 2.5) | 183 |
| moderate (2.5–7.6) | 40 |
| heavy (> 7.6) | 10 |

Ten heavy hours are too few to analyze alone. `dim_weather_hour` keeps all four bands; D6 analysis uses
**dry / light / moderate-or-heavy**. Heat regime: hours ≥ 32 °C (≈ 90 °F).

## 6. Data-quality rules

Each rule has a dimension, a severity and an owner. Severity: **fail** stops the load, **quarantine** keeps the row
out of gold with a reason code, **warn** loads it and reports. Excluded rows are reconciled by reason
(source rows → silver → excluded by reason → gold).

| Rule | Dimension | Severity | Owner |
|---|---|---|---|
| Required column missing (contract) | completeness | fail (file quarantined) | custodian |
| New column appears (contract) | consistency | warn | custodian |
| Pickup outside the file's month | validity | quarantine | custodian |
| Dropoff before pickup / trip > 6 h | validity | quarantine | custodian |
| Zone ID not in lookup, or 264/265 | completeness | warn → unknown member | steward |
| Negative fare or driver pay | validity | quarantine | steward |
| driver_pay > base fare | accuracy (business) | warn, kept and flagged (it is a finding) | steward |
| Wait > 60 min or < 0 (request → pickup or request → on scene), or on scene after pickup | validity | warn, excluded from wait averages | steward |
| Driver on scene before the request (about 1.8% of Uber/Lyft trips; likely scheduled rides) | validity | arrival wait left blank, trip kept | steward |
| Duplicate trip (identifying columns equal; keep the most complete copy) | uniqueness | quarantine | custodian |
| Weather hour missing | completeness | warn → unknown member | custodian |
| File arrives later than TLC schedule | timeliness | warn | custodian |

SQL checks are named after dbt test types (`unique`, `not_null`, `accepted_values`, `relationships`) without adopting dbt.

### What the silver build found (Nov 17, 2026)

Every source-month reconciles: source rows = silver rows = kept + excluded by reason (`control.reconciliation_silver`).

| Finding | Evidence | Handling |
|---|---|---|
| Yellow VendorID 1 publishes some trips twice: once as a Flex Fare record (payment_type 0, NULL rate code and passengers) and once as a metered record | 0 pairs in Jun, 13,531 Jul, 19,224 Aug, 25,340 Sep; every pair is VendorID 1 | Excluded as `duplicate`; the metered record (with payment method) is kept. A first build kept an arbitrary copy (16,145 Flex Fare copies kept in Sep) — fixed by ordering the de-duplication |
| One FHV base (B01717) reports trips lasting about 10.6 hours | 33,250 of 35,462 Aug FHV trips over 6 h; other months about 2,500 | Excluded as `duration_over_6h`; flag to the TLC as a reporting problem |
| HVFHV negative fare or driver pay | 1,140–6,749 trips a month | Excluded as `negative_amount` |
| Weather coverage | 2,928 local hours Jun–Sep = 122 days × 24, no gaps | — |

The remaining yellow payment_type 0 trips (1.17M in Sep) are not duplicates. TLC's current data dictionary defines
0 as **Flex Fare trip** (upfront price agreed in an app), so they map to their own payment-type member in gold, and
their rate code (NULL — no meter) maps to the unknown rate-code member.

### What the gold build found (Nov 17, 2026)

Every source-month reconciles: silver kept rows = `fact_trip` rows = trips summed in `fact_zone_hour`
(`control.reconciliation_gold`). No trip lacks a weather hour or (for Uber/Lyft) a pay rule.

| Finding | Evidence |
|---|---|
| `request_source` is the app behind a Flex Fare taxi trip | Sep yellow: filled on 1,164,987 of 1,165,000 Flex Fare trips and on 0 other trips |
| Uber and Lyft pay most drivers exactly the TLC per-trip floor | Median driver pay ÷ formula floor = 1.000 for both (Sep) |
| Below-floor share: Uber 8.9–11.7%, Lyft 3.6–4.9% by rain band | An indicator only: TLC assesses compliance on more than one trip, so this is not a violation count |
| Rain raises demand for both; Uber gains more | Trips per hour, dry → moderate/heavy: Uber +17%, Lyft +11%; Lyft share 27.1% → 26.1% |
| Lyft keeps more of each fare in rain; Uber does not | Take rate dry → moderate/heavy: Lyft 24.2% → 29.4%, Uber 22.3% → 24.0%; Lyft avg driver pay falls $20.22 → $18.12 |
| Waits lengthen in rain, Lyft still faster | Avg request → on scene: Lyft 4.1 → 5.5 min, Uber 4.7 → 5.9 min |
| 3.9M Uber/Lyft trips end outside NYC (zone 265) | Mapped to the out-of-town pay rate (Notice 26-03) |

These are raw band comparisons. Rain hours are not spread evenly over time of day and month, so D6 compares each
rain hour with dry hours at the same hour of day and day type before drawing conclusions.

## 7. Governance and metadata

- Owner: Head of Marketplace Strategy. Steward: Pricing analytics lead (defines take rate). Custodian: the builder.
- Classification: source data public; derived competitive analysis **confidential**.
- Technical metadata: `schema_inventory`, `schema_contract`. Operational: `load_control`, `load_log`,
  `contract_results`. Business: glossary below.

Glossary: **take rate** = (base fare − driver pay) / base fare, the share of the pre-tax fare the platform keeps;
not profit margin. **Negative take** = driver pay > base fare. **Wet hour** = latest routine report > 0 mm.
**CRZ trip** = pickup in an `is_crz_approx` zone.

## 8. Corrections log (AI-disclosure material)

| Original claim (from AI) | What the data or source showed | Evidence |
|---|---|---|
| `on_scene_datetime` is WAV-only, don't use it | Filled on 100% of Uber and Lyft trips Jun–Sep 2026 | own profiling query |
| Grain = service × zone × hour × weather regime | Weather adds no rows with one station; it is a dimension | course Session 6 slide 18 |
| Summed hourly precipitation | Specials repeat accumulations; would triple-count some hours | own profiling, Jul 6 2026 |
| 2025 pay row $1.241/$0.659 effective Mar 2025 | Those rates came from the 2025 rule (adopted June 25, 2025); before it, ≈ $1.361/mile | TLC rule text, checked Nov 17 |
| `request_source` appears only in yellow files | Also in green from 2026 | own `schema_inventory` |
| `COALESCE(cbd_congestion_fee, 0)` | Merges "not applicable" with "not charged" | design review |
| Ride-hail supply rises in rain because surge pays (Farber) | That is Brodeur & Nield's interpretation, not Farber | NBER w20604 |
| "~17% of Uber trips are negative take" | Was a journalism figure (Apr 2026); own Sep 2026 figure is 21.9% | own feasibility query |
| Yellow payment_type 0 is a broken "stub" record → unknown member | TLC defines 0 as Flex Fare trip; it is a real payment type | TLC yellow data dictionary, checked Nov 17 |
| Zone warning flagged everything outside 1–263 (AI's first SQL) | Flagged 4.8% of Uber/Lyft trips because they end in 265 "Outside of NYC", a real location; now only 264, NULL or not in lookup | D2 evidence pack, Nov 17 |
| Wait-outlier rule on request → pickup only (AI's first SQL) | A DQ test caught a 61-min arrival wait: 1,530 trips have on-scene after pickup. Rule now also checks request → on scene | `docs/DQ_REPORT.md`, Nov 17 |
| Dedup can keep any copy of a duplicate (AI's first SQL) | Kept the Flex Fare copy in 16,145 Sep pairs, losing payment method | own reconciliation query |

## 9. Alignment with the course ETL deck ("ETL vs. Data Wrangling")

The warehouse load is **ETL** in the deck's sense (repeatable, formal, structured target, slide 4); D2 profiling and
D6 exploration are **data wrangling** (analyst-led, exploratory, slides 5–7). D4/D5 should say so in one sentence.

**D5 structure = the deck's documentation checklist (slide 41):**

| Slide 41 item | Where it lives in this project |
|---|---|
| Complete map of the ETL process | data-flow diagram: source files → Stage → NDS → DDS, with control tables |
| Source systems | TLC CloudFront (monthly), NOAA NCEI (daily-updated yearly file), TLC zone CSV (static) |
| Metadata for source data | `schema_inventory`, `schema_contract`, `contract_results` |
| Transformation stages and steps | `sql/` files in run order + **source-to-target mapping** (below) |
| Exception handling | `load_log` actions (`failed`, `not_published`, `quarantined`), batch continues on failure |
| Data validation rules and procedures | section 6 rule table + reconciliation table |
| Metadata for loaded data | `load_control` (row counts, SHA-256, ETag, loaded_at) |
| Backup for staged data | raw files kept unmodified; replaced versions in `data/raw/_archive/` |

**Steps in ETL (slides 12–13), each answered in D5:** target data → sources → **source-to-target data mapping** →
extraction rules (HEAD check, ETag, monthly schedule) → transformation and cleansing rules (section 6) → aggregate
tables and granularity (`fact_zone_hour` from `fact_trip`) → staging area (Stage) → load procedures (`run.py`) →
**dimensions first, then facts**.

**Gap to close: a source-to-target mapping table** (one row per gold column: target table.column ← source.column per
service, transformation rule, DQ rule). Generated alongside the silver SQL so it cannot drift from the code.

**Transformation tasks (slides 25–27) with this project's concrete example:**

| Deck task | Example here |
|---|---|
| Selection / filtering | only completed trips in the file's month; fixtures excluded from gold |
| Format changes | GHCNh is all text → DOUBLE/TIMESTAMP; `trip_time` seconds → minutes |
| Coding changes | `Y`/`N` flags → BOOLEAN; payment type and rate code codes → dimension rows |
| Calculated fields ("store it or calculate it?") | `min_pay_floor` stored (needs the rule in force at load time); take rate calculated at query time (a ratio, not additive) |
| Date/time standards | weather UTC → America/New_York; trips already local |
| Key incompatibilities | `PULocationID` vs FHV `PUlocationID`; `hvfhs_license_num` vs `dispatching_base_num` → one `service_key` |
| Remove duplicates | TLC has no trip ID, so duplicates = identical rows (deck slide 91: "without unique keys, detection is more complex") |
| Summarization | `fact_zone_hour` |

**Integration (slides 28–30):** the deck's "one customer in three systems" exercise maps to "one trip market in four
sources" — yellow, green, FHV and HVFHV each describe a trip with different columns, codes and keys; `fact_trip`
is the unified view, joined to weather and zones through conformed dimensions.

**Loading (slides 35–38):** initial load (Jun–Aug), incremental load (Sep), full refresh of one month when TLC
restates a file. Dimensions are matched before insert so no duplicates (`MERGE`); facts are non-volatile (rows are
never updated — a restated month is deleted and reloaded as a unit); a fact whose key can't be matched gets the
unknown member (key 0) — the deck's "if there are errors, convert keys as needed."

**Cleaning (slides 86–91):** outliers are flagged, not deleted (the deck's "$2,000 sale" point — a 40-minute wait in
a thunderstorm may be real); missing values use the deck's "default value" option via unknown members.

**Course tools:** the deck uses Python and pandas. D2 profiling can pull query results into pandas DataFrames
(`con.sql(...).df()`) for the charts and summary statistics, while the heavy lifting stays in DuckDB SQL because
one HVFHV month (~21M rows) is too large to explore comfortably in pandas alone.

**Session 7, second half (ELT, dbt, orchestration).** The deck is not available; its content is inferred from what
Session 9 recaps (slides 15, 21, 22, 25, 36, 43, 72). The Alexamara design choices on Session 9 slide 25 are the model:

| Alexamara choice (Session 9 slide 25) | This project |
|---|---|
| Daily batch: data changes slowly | Monthly batch: TLC publishes monthly |
| ELT: raw tables retained, SQL transformations in the warehouse | Same: raw files retained, all transformations are SQL in DuckDB |
| Star schema | Same |
| Platform scheduler plus dbt | `run.py` + cron; dbt named as the production choice in D4, not adopted (time) |
| dbt tests plus a freshness check | SQL checks named after dbt tests; freshness check in `run.py status` (FHV Sep flagged STALE) |
| Idempotent through MERGE (slide 21) | MERGE for dimensions and weather; delete-and-insert per month for facts |
| Semantic layer (slide 43) | Gold metric views (take rate, negative-take share, wait) defined once from the glossary |

## 10. Remaining build order

1. ~~Silver~~ — done Nov 17: `silver.trips` (exclusions kept in place with a reason code rather than a separate
   table), `silver.weather_hour` (MERGE), `control.silver_build` (rebuilds only months whose bronze file changed
   **or whose cleaning rules changed** — a SHA-256 fingerprint of the cleaning SQL and mapping is stored per month),
   `control.reconciliation_silver`. Still to do: publish the source-to-target mapping as a document.
2. ~~Gold~~ — done Nov 17: eight dimensions (MERGE), `fact_trip` (104,165,643 rows) and `fact_zone_hour`, rebuilt per
   month only when silver changes (`control.gold_build`); metric views `gold.v_metrics_by_rain`,
   `gold.v_lyft_share_by_rain`; `control.reconciliation_gold`.
   Published Nov 17 to MotherDuck as `winning_bad_weather.gold` (dimensions, `fact_zone_hour`, metric views;
   `fact_trip` stays local) with `sql/90_publish_motherduck.sql` — a hybrid pattern for D4: build locally, serve
   the star schema from the cloud.
3. ~~DQ tests~~ — done Nov 17: 42 tests in `pipeline/dq.py` (`python3 run.py test` → `docs/DQ_REPORT.md`); all pass,
   one freshness warning (FHV Sep not published). Source-to-target mapping generated from the code
   (`python3 run.py docs` → `docs/SOURCE_TO_TARGET.md`).
4. ~~D2 evidence pack~~ — done Nov 17: `python3 run.py profile` → `docs/D2_EVIDENCE.md` + 6 charts in `docs/d2/`
   (access, structure, granularity, accuracy, scope, keep/exclude decisions; every source month by month).
5. ~~D2 written report~~ — done Nov 30: drafted around the evidence pack as a shareable doc (Claude Docs; exports
   to Word/PDF).
6. ~~D3 diagrams~~ — done Nov 30: `python3 run.py diagrams` → `docs/d3/data_flow.{dot,svg,png}` (Stage → NDS → DDS
   with control tables and consumers) and `docs/d3/star_schema.{dot,svg,png}` (both facts, eight dimensions, every
   column, PK/FK/degenerate keys, role-played zone). Generated from the warehouse catalog, so they cannot drift.
7. ~~D6 example queries~~ — done Nov 30: `python3 run.py analyze` → `docs/D6_ANALYSIS.md` + `docs/d6/*.png`.
   Each wet hour is compared with dry hours of the same month, clock hour and day type; 95% intervals by resampling
   rainy days. Moderate/heavy rain vs matched dry hours: demand Uber +18.8%, Lyft +13.2%; Lyft gets 20.6% of the
   extra Uber+Lyft trips (interval 10.1–38.3%) against a normal 27.1% share; Lyft take rate +5.4 pts (29.4% vs
   24.0%) as average driver pay falls $20.10 → $18.12; Uber +2.3 pts. Waits +35% Lyft, +29% Uber; Lyft stays
   faster everywhere except Manhattan.
8. Open: refresh the MotherDuck copy (`sql/90_publish_motherduck.sql`, needs sign-in); load FHV September when TLC
   publishes it (`python3 run.py load --sources fhv --periods 2026-09`, then silver, gold, test).
