# rideshare

[![dbt](https://img.shields.io/badge/dbt-1.9.5-FF694B?logo=dbt&logoColor=white)](dbt_project.yml)
[![Warehouse](https://img.shields.io/badge/warehouse-Redshift%20emulator-336791)](profiles.yml)
[![License](https://img.shields.io/badge/license-unspecified-lightgrey)](dbt_project.yml)

## One-Liner Summary

The `rideshare` dbt project turns the raw RideWave OLTP extracts in `staging` into audited
silver views and business-ready gold marts, so analysts can query ride, payment, driver and
city performance without touching the operational schema.

## Table of Contents

- [Overview](#overview)
- [Quick Start](#quick-start)
- [Architecture & Design Decisions](#architecture--design-decisions)
- [Complete Processing Flow](#complete-processing-flow)
- [API Reference](#api-reference)
- [Model / Audit Log](#model--audit-log)
- [Error Scenarios & Recovery](#error-scenarios--recovery)
- [Configuration](#configuration)
- [Sandbox Testing](#sandbox-testing)
- [Security](#security)
- [Dependencies](#dependencies)
- [Installation](#installation)
- [Performance Characteristics](#performance-characteristics)
- [Development & Testing](#development--testing)
- [Troubleshooting](#troubleshooting)
- [License](#license)

## Overview

| Capability | How it works |
|---|---|
| Latest-state silver | `slv_*` views keep one row per key via `row_number()` |
| Append-only tables | `slv_ride_status_history` and `slv_ride_ratings` pass rows through |
| Ride fact table | `fct_rides` joins rides, fares, payments, ratings and cities |
| Payment retries | `fct_payment_attempts` keeps one row per attempt |
| Conformed dimensions | four `dim_*` tables expose stable `*_id` keys |
| Pre-aggregated marts | four `agg_*` tables answer daily, hourly and driver questions |

The project sits at the end of the medallion pipeline shown in
`simulator/architecture.png`: the simulator writes a Postgres OLTP database, `pipeline.extract`
copies changed rows to S3 bronze, `pipeline.load` COPYs them into the Redshift emulator's
`staging` schema, and dbt owns everything from there. dbt never reads S3: bronze is the
replayable archive, `staging` is the contract dbt consumes.

Every model is validated on build. `dbt build` runs 21 models plus 60 tests, so a green build
means the silver layer has unique keys, the fact table references real dimensions, and money
columns are never negative.

## Quick Start

Run these from the repository root (`UberBaridi/`), not from inside `dbt/`.

1. **Install and start the OLTP database**

   ```bash
   make install      # creates .venv, installs requirements-dev.txt, copies .env
   make up           # starts postgres:16-alpine and waits for pg_isready
   make migrate      # alembic upgrade head
   ```

2. **Provision the emulated warehouse and bucket** (idempotent, takes up to 5 minutes)

   ```bash
   make infra        # Floci VPC, S3 bucket, IAM roles, Redshift cluster, rideshare_dw
   ```

3. **Generate history and land it in staging**

   ```bash
   make seed && make backfill months=12 riders=5000 drivers=1000
   make pipeline     # Postgres -> S3 bronze -> staging, 11 tables
   ```

4. **Build and test the medallion layers**

   ```bash
   make dbt          # exports DBT_* from DescribeClusters, then dbt build
   ```

5. **Explore the result**

   ```bash
   .venv/bin/python -m pipeline status   # watermarks + staging row counts
   make metabase                          # dashboard over gold.* on :3000
   ```

## Architecture & Design Decisions

### Why Silver Is Views and Gold Is Tables

`dbt_project.yml` materializes `silver` as `view` and `gold` as `table`. Silver models are
thin dedupe projections - one window function over a staging table - so materializing them
would only duplicate storage and add a refresh step that can go stale. Gold models join five
silver models and aggregate over the whole ride history, so they must be tables: Metabase and
DBeaver query them repeatedly, and a view would re-run the joins on every dashboard load.

```yaml
models:
  rideshare:
    silver:
      +schema: silver
      +materialized: view
    gold:
      +schema: gold
      +materialized: table
```

Because silver is a view, a late-arriving staging row is visible the moment `pipeline.load`
commits, even before `dbt run`. Only the gold tables need a rebuild.

### Why Deduplication Uses row_number() Instead of merge

Staging is append-only by design: every extract writes new rows for changed entities, so
`staging.rides` legitimately holds several versions of the same ride. The `latest_rows` macro
resolves this with a window function rather than a merge or upsert:

```sql
select * from (
    select *, row_number() over (
        partition by id order by updated_at desc
    ) as _rn
    from staging.rides
) ranked
where _rn = 1
```

A merge would need a writable object and per-row matching; a window function gives the same
answer in one pass and works identically on the Postgres-backed Redshift emulator. `_rn` is
left in the output on purpose: an auditor can query `slv_rides where _rn > 1` to see how many
versions were discarded for any key, which a merge would have destroyed.

The macro takes `(source_name, table_name, key, order_by)` so each model states its own grain.
`slv_driver_locations` partitions by `driver_id`, `slv_fares` by `ride_id`, everything else by
`id`.

### Why Two Tables Bypass Deduplication Entirely

`ride_status_history` and `ride_ratings` have no `updated_at` column because they are event
logs: a status change or a rating is written once and never revised. Applying `latest_rows` to
them would collapse the entire status timeline to one row per ride and silently destroy the
audit trail. Both models are therefore plain `select *` pass-throughs, and
`tests/test_pipeline.py::test_append_only_tables_are_the_ones_without_updated_at` enforces the
rule: a table is append-only if and only if it lacks `updated_at`.

### Why Interval Arithmetic Lives in a Macro

`seconds_between(start_col, end_col)` branches on `target.type`:

```sql
{% macro seconds_between(start_col, end_col) -%}
    {%- if target.type == 'redshift' -%}
        datediff(second, {{ start_col }}, {{ end_col }})
    {%- else -%}
        extract(epoch from ({{ end_col }} - {{ start_col }}))
    {%- endif -%}
{%- endmacro %}
```

`fct_rides` needs three duration measures (`seconds_to_accept`, `seconds_to_start`,
`ride_seconds`). Writing the dialect check once means the fact table reads like business logic
and the project can move to real Redshift without touching a model. `extract(epoch ...)` also
returns `NULL` for any missing timestamp, which is exactly what an unfinished ride should show.

### Why generate_schema_name Is Overridden

dbt's default would create `staging_silver` and `staging_gold` because the profile's target
schema is `staging`. The override keeps the configured name verbatim:

```sql
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema }}
    {%- else -%}
        {{ custom_schema_name | trim }}
    {%- endif -%}
{%- endmacro %}
```

Metabase cards and DBeaver queries hardcode `gold.agg_daily_rides` and friends. Predictable
schema names are part of the contract with consumers, not an implementation detail.

### Why the Warehouse Is Loaded by COPY, Not dbt Seeds

Bronze objects are written by `pipeline.extract` as one CSV per table per run, under
`bronze/<table>/ingest_date=YYYY-MM-DD/run=<run_id>/<table>.csv`. `pipeline.load` issues
`COPY ... FROM 's3://...' IAM_ROLE '...' CSV IGNOREHEADER 1`. dbt seeds would require the
files to live in the repo and would re-upload them on every build, which defeats both the
incremental watermark design and the S3 archive. dbt's job starts at `staging`, and
`models/sources.yml` declares exactly that boundary.

## Complete Processing Flow

### End-to-End Medallion Flow

```
Simulator (seed | backfill | live)
  │
  ├──► FastAPI service ──► Postgres OLTP (ridewave)
  │
  └──► pipeline.extract  (REPEATABLE READ snapshot, watermark per table)
         │
         ├──► s3://rideshare-data-warehouse/bronze/<table>/ingest_date=…/run=…/<table>.csv
         └──► bronze/_manifests/<run_id>.json  +  state/watermarks.json
                │
                ▼
         pipeline.load   COPY … IAM_ROLE → staging.<table>   (+ staging._load_log)
                │
                ▼
         dbt sources (schema: staging)
                │
                ├──► silver views   (latest_rows dedupe → 1 row per key)
                │
                └──► gold tables    (dimensions, facts, aggregates)
                        │
                        ├──► Metabase  "RideWave operations" dashboard
                        └──► DBeaver / SQL clients
```

Walkthrough:

- **Generation** - `python -m simulator seed` writes locations, riders, drivers, vehicles and
  one active `driver_vehicles` assignment per driver. `backfill` replays up to 12 months of
  ride traffic in 10-minute buckets; `live` drives the same lifecycle through the FastAPI
  service instead of the database.
- **Extraction** - `pipeline.extract` opens one `REPEATABLE READ` transaction, selects rows
  above each table's stored watermark, writes one CSV per non-empty table, and records the
  highest watermark seen in `pending` state. The transaction is rolled back: extraction is
  read-only.
- **Archive** - each CSV lands under a day-partitioned, run-partitioned key. A manifest for
  the run lists every object, its row count and both watermarks.
- **Load** - `pipeline.load` creates the staging schema from `pipeline/staging.sql`, COPYs each
  object with the cluster's IAM role, and inserts one `_load_log` row per object. Objects
  already in `_load_log` are skipped with `rows_loaded = 0`.
- **Commit the watermarks** - only after every COPY succeeds does `pipeline.extract.save_state`
  overwrite `state/watermarks.json`. A failed load therefore leaves the watermarks behind and
  the next run re-extracts the same rows.
- **Silver** - 9 of 11 models dedupe `staging` to the newest version per key; 2 pass append-only
  event tables through untouched.
- **Gold** - `fct_rides` joins rides, fares, payment aggregates, ratings and both location
  cities. Dimensions join current assignment/city state. Four aggregates roll the fact table up.
- **Consumption** - Metabase connects to `gold` over the discovered cluster endpoint; the seven
  provisioned cards read only `gold.*`.

### Incremental Extract & Watermark Flow

```
                 state/watermarks.json
                          │
        value = "2026-11-15T08:30:00+00:00"
                          │
                          ▼
   predicate(rides, after, until)
        updated_at > '2026-11-15T08:30:00+00:00'
        AND updated_at <= '2026-11-16T12:00:00+00:00'
                          │
        ┌─────────────────┴──────────────────┐
        │  rows found?                       │
        ├── no ──► table skipped this run    │
        └── yes ─► CSV + manifest entry      │
                          │
                          ▼
                  COPY into staging
                          │
                ┌─────────┴─────────┐
                │ all COPY ok?      │
                ├── no  ──► keep old watermark, next run retries
                └── yes ─► write watermark = max(updated_at)
```

- Mutable tables (`updated_at`) use a **strict lower bound and an inclusive upper bound**
  (`> after AND <= until`), so rows written while the run is in progress belong to the next
  batch and never slip between two extracts.
- Append-only tables (`ride_status_history`, `ride_ratings`) use `id > watermark` with **no
  upper bound**, because ids are monotonic and rows are never revised.
- The first run has no lower bound at all: `predicate(rides, None, until)` returns only
  `"updated_at" <= '...'`, so the whole backfilled history lands in bronze.
- `_load_log` makes the load step idempotent independently of the watermarks, so a crash
  between COPY and state write cannot double-load an object.

### Staging → Silver Dedupe Flow

```
staging.rides  (3 versions of ride 9001, 2 of ride 9002)
  │
  │  row_number() over (partition by id order by updated_at desc)
  ▼
┌────────┬─────────────────────┬───────┐
│ id     │ updated_at          │ _rn   │
├────────┼─────────────────────┼───────┤
│ 9001   │ 2026-11-16 10:04:11 │   1   │  ◄── kept
│ 9001   │ 2026-11-16 09:58:02 │   2   │
│ 9001   │ 2026-11-15 22:31:47 │   3   │
│ 9002   │ 2026-11-16 11:12:09 │   1   │  ◄── kept
│ 9002   │ 2026-11-16 11:02:55 │   2   │
└────────┴─────────────────────┴───────┘
  │
  ▼
slv_rides  (1 row per id, _rn = 1)
```

- `latest_rows` emits `select *` from the ranked subquery, so every staging column survives,
  plus `_rn`.
- Ties on `updated_at` are broken arbitrarily. That is acceptable because the loader extracts
  a row once per distinct `updated_at` value and the OLTP `audit_*` triggers set it from a
  single clock.
- `slv_driver_locations` partitions by `driver_id`, which is the primary key of
  `driver_locations_latest`; `slv_fares` partitions by `ride_id` because a ride has one fare.

### Gold Fact Assembly

```
slv_rides ───────┐
slv_fares ───────┤  left join on ride_id
slv_payments ────┤  group by ride_id → attempts, captured, tip, refunded, paid_at
slv_ride_ratings ┤  left join on ride_id
slv_locations ───┘  joined twice: pickup_city, dropoff_city
        │
        ▼
   fct_rides  (one row per ride)
        │
        ├──► agg_daily_rides          (requested_date, pickup_city)
        ├──► agg_hourly_demand        (requested_date, requested_hour, pickup_city)
        ├──► agg_driver_performance   (driver_id)
        └──► agg_cancellations        (pickup_city, cancelled_by, cancel_reason)
```

- Payments are pre-aggregated in a CTE before the join, so a ride with two attempts still
  produces exactly one fact row. `payment_attempts` counts attempts, `captured_amount` takes
  the captured amount, and `last_failure_reason` keeps the most recent failure text.
- `is_completed`, `is_cancelled` and `is_paid` are 0/1 flags so the aggregates can `sum()`
  without `case` expressions at query time.
- `agg_cancellations` divides by `sum(count(*)) over (partition by pickup_city)` to get each
  reason's share of that city's cancellations.
- `agg_driver_performance` filters `where driver_id is not null`, so rides cancelled before
  dispatch never create a phantom driver row.

## API Reference

Not applicable - this is a dbt project, not a service. It exposes no HTTP routes and no
controllers. Its interfaces are three CLI commands and one SQL schema contract.

### `python -m pipeline run`

Extracts changed rows to bronze, COPYs them into staging, and advances the watermarks.

| Argument | Type | Required | Description |
|---|---|---|---|
| *(none)* | - | no | `run` is the default subcommand |

Success output (stdout, exit 0):

```text
run 20261120T091512Z-a1b2c3  (until 2026-11-20T09:15:12+00:00)
table                       rows    loaded  key
rides                       1842      1842  bronze/rides/ingest_date=2026-11-20/run=…/rides.csv
...
total: 4,193 rows
```

When nothing is above the stored watermarks:

```text
run 20261120T101500Z-9f3c21: nothing new since the stored watermarks
```

Failure behaviour and exit status:

| Error | Status | Body / behaviour |
|---|---|---|
| Cluster `rideshare-warehouse` missing | exit 1 | `cluster rideshare-warehouse not found` |
| Cluster not `available` | exit 1 | `cluster rideshare-warehouse is creating` |
| `REDSHIFT_MASTER_PASSWORD` unset | exit 1 | `REDSHIFT_MASTER_PASSWORD is not set` |
| COPY rejected by the warehouse | exit 1 | psycopg error propagates; watermarks not advanced |

### `python -m pipeline status`

Prints the bucket, the state key, and one line per table with its watermark column, stored
value and current staging row count.

```text
bucket s3://rideshare-data-warehouse  state state/watermarks.json
table                   watermark                 value                          staged
rides                   updated_at                2026-11-20T09:15:12+00:00        1842
ride_status_history     id                        38411                            38411
```

`staged` is `-1` for a table that does not exist yet in the warehouse.

### `python -m pipeline dbt-env`

Prints shell exports for dbt. The emulator publishes a dynamic host port, so the endpoint is
resolved through `DescribeClusters` on every call instead of being hardcoded.

```bash
export DBT_HOST=172.18.0.4
export DBT_PORT=5439
export DBT_USER=dwadmin
export DBT_PASSWORD='...'
export DBT_DBNAME=rideshare_dw
```

`make dbt` evaluates this output before invoking dbt, so no credentials are ever written into
`profiles.yml`.

## Model / Audit Log

### Sources — `models/sources.yml`

One source named `staging`, schema `staging`, with 11 tables: `rides`, `ride_status_history`,
`riders`, `drivers`, `vehicles`, `driver_vehicles`, `driver_locations_latest`, `locations`,
`fares`, `payments`, `ride_ratings`. These are the only objects dbt is allowed to read from the
warehouse's raw layer.

### `slv_rides`

Model: `rideshare.silver.slv_rides` - newest version of every ride.

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Ride key; unique in silver |
| `rider_id` | bigint | Requesting rider; tested for existence in `slv_riders` |
| `driver_id` | bigint | Assigned driver, null until acceptance |
| `vehicle_id` | bigint | Vehicle frozen at acceptance |
| `pickup_location_id` | bigint | FK to `slv_locations` |
| `dropoff_location_id` | bigint | FK to `slv_locations` |
| `requested_at` | timestamptz | Request time; drives daily/hourly grains |
| `accepted_at` | timestamptz | Acceptance time |
| `start_time` | timestamptz | Trip start |
| `end_time` | timestamptz | Trip end |
| `status` | varchar | `requested \| accepted \| in_progress \| completed \| cancelled` |
| `distance_miles` | numeric | Road distance |
| `cancel_reason` | varchar | Reason code, null when not cancelled |
| `cancelled_by` | varchar | `rider \| driver \| system` |
| `updated_at` | timestamptz | Version clock used for dedupe |
| `_rn` | bigint | Always `1`; versions discarded on purpose |

Methods: none. Implemented by `latest_rows('staging', 'rides', 'id', 'updated_at')`.

### `slv_riders`

Model: `rideshare.silver.slv_riders`

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Rider key |
| `name` | varchar | Display name |
| `email` | varchar | Contact email (unique in OLTP) |
| `phone` | varchar | Contact phone (unique in OLTP) |
| `created_at` | timestamptz | Signup time |
| `updated_at` | timestamptz | Dedupe clock |
| `_rn` | bigint | Always `1` |

### `slv_drivers`

Model: `rideshare.silver.slv_drivers`

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Driver key |
| `name` | varchar | Display name |
| `license_number` | varchar | Licence (unique in OLTP) |
| `status` | varchar | `offline \| available \| on_trip` per the accepted-values test |
| `created_at` | timestamptz | Signup time |
| `updated_at` | timestamptz | Dedupe clock; also the change time of the final status |
| `_rn` | bigint | Always `1` |

### `slv_vehicles`

Model: `rideshare.silver.slv_vehicles`

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Vehicle key |
| `make` | varchar | Manufacturer; drives fare tier via OLTP pricing |
| `model` | varchar | Model name |
| `year` | smallint | Model year |
| `color` | varchar | Colour |
| `license_plate` | varchar | Plate (unique in OLTP) |
| `created_at` | timestamptz | Creation time |
| `updated_at` | timestamptz | Dedupe clock |
| `_rn` | bigint | Always `1` |

### `slv_locations`

Model: `rideshare.silver.slv_locations`

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Location key |
| `address_line` | varchar | Street address |
| `city` | varchar | City, not-null tested; used in every city aggregate |
| `state` | varchar | Two-letter state |
| `zip_code` | varchar | Postal code |
| `latitude` | numeric | Decimal degrees |
| `longitude` | numeric | Decimal degrees |
| `created_at` | timestamptz | Creation time |
| `updated_at` | timestamptz | Dedupe clock |
| `_rn` | bigint | Always `1` |

### `slv_driver_vehicles`

Model: `rideshare.silver.slv_driver_vehicles` - assignment history, including closed rows.

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Assignment key |
| `driver_id` | bigint | Driver |
| `vehicle_id` | bigint | Vehicle |
| `assigned_from` | timestamptz | Assignment start |
| `assigned_to` | timestamptz | Assignment end; `null` marks the active assignment |
| `updated_at` | timestamptz | Dedupe clock |
| `_rn` | bigint | Always `1` |

`dim_drivers` selects `where assigned_to is null`, which the OLTP partial unique index keeps
to at most one row per driver.

### `slv_driver_locations`

Model: `rideshare.silver.slv_driver_locations` - one row per driver, current city.

| Field | Type | Purpose |
|---|---|---|
| `driver_id` | bigint | Driver key; the dedupe key for this model |
| `location_id` | bigint | Last known location, nullable |
| `city` | varchar | Denormalised city from the OLTP serving cache |
| `latitude` | numeric | Last known latitude |
| `longitude` | numeric | Last known longitude |
| `updated_at` | timestamptz | Dedupe clock |
| `_rn` | bigint | Always `1` |

### `slv_fares`

Model: `rideshare.silver.slv_fares` - quoted fare per ride.

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Fare key |
| `ride_id` | bigint | Ride key; unique in silver |
| `base_fare` | numeric | Base component |
| `distance_fare` | numeric | Distance component |
| `time_fare` | numeric | Time component |
| `surge_multiplier` | numeric | 1.00-10.00 multiplier |
| `total_fare` | numeric | Quoted total, surfaced as `quoted_total` in gold |
| `computed_at` | timestamptz | Quote time |
| `updated_at` | timestamptz | Dedupe clock |
| `_rn` | bigint | Always `1` |

### `slv_payments`

Model: `rideshare.silver.slv_payments` - one row per payment attempt.

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Attempt key |
| `ride_id` | bigint | Ride being paid for |
| `amount` | numeric | Attempt amount |
| `tip_amount` | numeric | Tip on this attempt |
| `payment_method` | varchar | `card \| wallet \| cash` |
| `payment_status` | varchar | `captured \| failed \| refunded` per the accepted-values test |
| `transaction_time` | timestamptz | Attempt time; orders `attempt_number` |
| `idempotency_key` | varchar | Globally unique key from the OLTP write |
| `failure_reason` | varchar | Processor decline text, null on success |
| `updated_at` | timestamptz | Dedupe clock |
| `_rn` | bigint | Always `1` |

### `slv_ride_status_history`

Model: `rideshare.silver.slv_ride_status_history` - append-only status audit trail.

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Event key |
| `ride_id` | bigint | Ride whose status changed |
| `status` | varchar | Status reached |
| `changed_at` | timestamptz | Event time |

No dedupe: the model is `select * from source('staging', 'ride_status_history')`.

### `slv_ride_ratings`

Model: `rideshare.silver.slv_ride_ratings` - append-only, one rating per rated ride.

| Field | Type | Purpose |
|---|---|---|
| `id` | bigint | Rating key |
| `ride_id` | bigint | Rated ride; unique in silver |
| `rider_id` | bigint | Rating rider |
| `driver_id` | bigint | Rated driver |
| `rating_for_driver` | smallint | 1-5, asserted by an accepted-values test |
| `created_at` | timestamptz | Rating time |

### `fct_rides`

Model: `rideshare.gold.fct_rides` - one row per ride with fare, payment, rating and durations.

| Field | Type | Purpose |
|---|---|---|
| `ride_id` | bigint | Grain; unique and not-null tested |
| `rider_id` | bigint | FK tested against `dim_riders.rider_id` |
| `driver_id` | bigint | FK tested against `dim_drivers.driver_id` |
| `vehicle_id` | bigint | Vehicle frozen at acceptance |
| `pickup_location_id` | bigint | FK tested against `dim_locations.location_id` |
| `dropoff_location_id` | bigint | Dropoff location |
| `pickup_city` | varchar | Joined from `slv_locations` |
| `dropoff_city` | varchar | Joined from `slv_locations` |
| `requested_date` | date | `cast(requested_at as date)` |
| `requested_hour` | integer | `extract(hour from requested_at)` |
| `status` | varchar | Ride status, accepted-values tested |
| `requested_at` / `accepted_at` / `start_time` / `end_time` | timestamptz | Lifecycle timestamps |
| `seconds_to_accept` | numeric | `accepted_at - requested_at` |
| `seconds_to_start` | numeric | `start_time - accepted_at` |
| `ride_seconds` | numeric | `end_time - start_time` |
| `distance_miles` | numeric | Road distance |
| `cancel_reason` | varchar | Reason code |
| `cancelled_by` | varchar | `rider \| driver \| system` |
| `quoted_total` | numeric | Fare quoted at completion |
| `surge_multiplier` | numeric | Surge at quote time |
| `payment_attempts` | bigint | Attempts recorded for the ride |
| `captured_amount` | numeric | Captured charge; `not_negative` tested |
| `tip_amount` | numeric | Captured tip |
| `refunded_amount` | numeric | Refunded charge |
| `paid_at` | timestamptz | Earliest captured attempt |
| `last_failure_reason` | varchar | Latest failed attempt text |
| `rating_for_driver` | smallint | 1-5 or null |
| `rated_at` | timestamptz | Rating time |
| `is_completed` | integer | 1 when `status = 'completed'` |
| `is_cancelled` | integer | 1 when `status = 'cancelled'` |
| `is_paid` | integer | 1 when `captured_amount` is not null |

### `fct_payment_attempts`

Model: `rideshare.gold.fct_payment_attempts` - one row per attempt; retries keep earlier rows.

| Field | Type | Purpose |
|---|---|---|
| `payment_attempt_id` | bigint | Grain; unique |
| `ride_id` | bigint | FK tested against `fct_rides.ride_id` |
| `attempt_number` | bigint | `row_number()` over `(ride_id)` ordered by `transaction_time, id` |
| `amount` | numeric | Attempt amount |
| `tip_amount` | numeric | Attempt tip |
| `payment_method` | varchar | `card \| wallet \| cash` |
| `payment_status` | varchar | `captured \| failed \| refunded` |
| `transaction_time` | timestamptz | Attempt time |
| `idempotency_key` | varchar | Unique charge key |
| `failure_reason` | varchar | Decline text |

### `dim_riders`

Model: `rideshare.gold.dim_riders`

| Field | Type | Purpose |
|---|---|---|
| `rider_id` | bigint | Primary key; unique tested |
| `name` | varchar | Display name |
| `email` | varchar | Contact email |
| `phone` | varchar | Contact phone |
| `created_at` | timestamptz | Signup time |
| `updated_at` | timestamptz | Last change |

### `dim_drivers`

Model: `rideshare.gold.dim_drivers`

| Field | Type | Purpose |
|---|---|---|
| `driver_id` | bigint | Primary key; unique tested |
| `name` | varchar | Display name |
| `license_number` | varchar | Licence number |
| `status` | varchar | Latest driver status |
| `current_city` | varchar | From `slv_driver_locations` |
| `vehicle_id` | bigint | Active assignment (`assigned_to is null`) |
| `vehicle_make` / `vehicle_model` / `vehicle_year` | mixed | Active vehicle |
| `vehicle_color` / `license_plate` | mixed | Active vehicle |
| `created_at` | timestamptz | Signup time |
| `updated_at` | timestamptz | Last change |

Joins `slv_drivers` to the active `slv_driver_vehicles` row, `slv_vehicles` and
`slv_driver_locations`. A driver with no active assignment keeps the row with null vehicle
attributes.

### `dim_vehicles`

Model: `rideshare.gold.dim_vehicles`

| Field | Type | Purpose |
|---|---|---|
| `vehicle_id` | bigint | Primary key; unique tested |
| `make` / `model` / `year` / `color` / `license_plate` | mixed | Vehicle attributes |
| `created_at` | timestamptz | Creation time |
| `updated_at` | timestamptz | Last change |

### `dim_locations`

Model: `rideshare.gold.dim_locations`

| Field | Type | Purpose |
|---|---|---|
| `location_id` | bigint | Primary key; unique tested |
| `address_line` | varchar | Street address |
| `city` / `state` / `zip_code` | varchar | Administrative fields |
| `latitude` / `longitude` | numeric | Decimal degrees |
| `created_at` | timestamptz | Creation time |
| `updated_at` | timestamptz | Last change |

### `agg_daily_rides`

Model: `rideshare.gold.agg_daily_rides` - grain `(requested_date, pickup_city)`; enforced by
`tests/assert_daily_rides_grain.sql`.

| Field | Type | Purpose |
|---|---|---|
| `requested_date` | date | Request day |
| `pickup_city` | varchar | City of pickup |
| `requested_rides` | bigint | Rides requested |
| `completed_rides` | bigint | `sum(is_completed)` |
| `cancelled_rides` | bigint | `sum(is_cancelled)` |
| `gross_revenue` | numeric | Captured + tips on completed rides; `not_negative` tested |
| `avg_captured_fare` | numeric | Mean captured fare on completed rides |
| `completion_rate` | numeric | `completed / requested`, 4 decimals |

### `agg_driver_performance`

Model: `rideshare.gold.agg_driver_performance`

| Field | Type | Purpose |
|---|---|---|
| `driver_id` | bigint | Grain; unique tested |
| `assigned_rides` | bigint | Rides with a driver assigned |
| `completed_rides` / `cancelled_rides` | bigint | Outcome counts |
| `gross_earnings` | numeric | Captured + tips on completed rides |
| `avg_rating` | numeric | Mean `rating_for_driver`, 3 decimals |
| `ratings_received` | bigint | Non-null ratings |

### `agg_cancellations`

Model: `rideshare.gold.agg_cancellations` - grain `(pickup_city, cancelled_by, cancel_reason)`.

| Field | Type | Purpose |
|---|---|---|
| `pickup_city` | varchar | City |
| `cancelled_by` | varchar | Actor |
| `cancel_reason` | varchar | Reason code |
| `cancelled_rides` | bigint | Count; not-null tested |
| `share_of_city_cancellations` | numeric | Share within the city, 4 decimals |

### `agg_hourly_demand`

Model: `rideshare.gold.agg_hourly_demand` - grain `(requested_date, requested_hour,
pickup_city)`.

| Field | Type | Purpose |
|---|---|---|
| `requested_date` | date | Request day |
| `requested_hour` | integer | Hour of day, 0-23 |
| `pickup_city` | varchar | City |
| `requested_rides` / `completed_rides` | bigint | Volume |
| `avg_surge_multiplier` | numeric | Mean surge, 3 decimals |

### Constraints and Uniqueness Rules

| Object | Rule | Enforced by |
|---|---|---|
| `slv_rides.id` | unique, not null | schema test |
| rider, driver, vehicle, location ids | unique, not null | schema test |
| `slv_driver_locations.driver_id` | unique, not null | schema test |
| `slv_fares.ride_id` | unique, not null | schema test |
| `slv_payments.id` | unique, not null | schema test |
| `slv_ride_ratings.ride_id` | unique, not null | schema test |
| `fct_rides.ride_id` | unique, not null | schema test |
| `fct_payment_attempts.payment_attempt_id` | unique, not null | schema test |
| `dim_*.{dim}_id` | unique, not null | schema test |
| `agg_daily_rides (requested_date, pickup_city)` | one row per grain | singular test |
| `fct_rides` row count | equals `count(distinct staging.rides.id)` | singular test |

## Error Scenarios & Recovery

| Scenario | What happens | Recovery |
|---|---|---|
| Cluster not provisioned | exits 1: `cluster rideshare-warehouse not found` | `make infra` |
| Cluster starting | exits 1: `cluster ... is creating` | re-run after it is available |
| Password missing | exits 1; dbt cannot authenticate | `make infra` writes `.env` |
| COPY fails partway | earlier COPYs committed and logged | re-run; loaded objects skipped |
| Killed after COPY | rows exist; watermarks lag | re-run; `_load_log` prevents duplicates |
| Nothing new | prints the nothing-new message, exit 0 | expected on an idle database |
| `dbt build` cannot connect | `connection ... refused` | `make dbt` (it exports `DBT_*`) |
| `staging.rides` missing | build fails at source resolution | `make pipeline` once |
| New OLTP enum value | `accepted_values` fails, build stops | extend the list in `schema.yml` |
| Driver suspended | `slv_drivers.status` test fails | add `suspended` before `live` |
| Negative money in the fact | `not_negative` fails on `captured_amount` | inspect the OLTP row |
| Duplicate silver rides | `unique` on `slv_rides.id` fails | reload staging, re-run extraction |
| Fact row count mismatch | `assert_ride_count_matches_staging` fails | re-run `make dbt` |
| Aggregation grain breach | `assert_daily_rides_grain` fails | inspect `fct_rides.requested_date` |

## Configuration

### Model Configuration (`dbt_project.yml`)

| Layer | Schema | Materialization | Notes |
|---|---|---|---|
| `silver` | `silver` | `view` | Dedupe projections, always current |
| `gold` | `gold` | `table` | Rebuilt by every `dbt build` |

Project metadata: name `rideshare`, version `1.0.0`, `config-version: 2`, profile `rideshare`,
`model-paths: [models]`, `macro-paths: [macros]`, `target-path: target`, clean targets
`target`, `dbt_packages`, `logs`.

### dbt Connection (`profiles.yml`)

| Variable | Default | Description |
|---|---|---|
| `DBT_HOST` | `localhost` | Cluster endpoint from `DescribeClusters` |
| `DBT_PORT` | `5439` | Dynamic port published by the emulator |
| `DBT_USER` | `dwadmin` | Warehouse master user |
| `DBT_PASSWORD` | *(empty)* | From `.env`, exported by `pipeline dbt-env` |
| `DBT_DBNAME` | `rideshare_dw` | Warehouse database |

Profile settings: target schema `staging`, 4 threads, `connect_timeout: 15`,
`keepalives_idle: 0`. The profile is Postgres-flavoured and points at the emulator; the
`seconds_between` macro still branches on `target.type == 'redshift'` for a future migration.

### Pipeline Environment

| Variable | Default | Description |
|---|---|---|
| `S3_DATA_BUCKET` | `rideshare-data-warehouse` | Bronze bucket |
| `AWS_ENDPOINT_URL` | `http://localhost:4566` | Floci endpoint |
| `AWS_DEFAULT_REGION` | `us-east-1` | Region |
| `PIPELINE_STATE_KEY` | `state/watermarks.json` | Watermark object key |
| `PIPELINE_BRONZE_PREFIX` | `bronze` | Bronze key prefix |
| `PIPELINE_STAGING_SCHEMA` | `staging` | Schema the loader writes |
| `REDSHIFT_CLUSTER_IDENTIFIER` | `rideshare-warehouse` | Cluster to describe |
| `REDSHIFT_DB_NAME` | `rideshare_dw` | Warehouse database |
| `REDSHIFT_MASTER_USERNAME` | `dwadmin` | Master user |
| `REDSHIFT_MASTER_PASSWORD` | from `.env` | Generated by `infra/provision.py` |
| `REDSHIFT_ROLE_ARN` | *(unset)* | Overrides the cluster's `DefaultIamRoleArn` |

## Sandbox Testing

The simulator generates the data this project transforms. It is not a mock server: `seed` and
`backfill` write to Postgres directly, and `live` drives the FastAPI service over HTTP.

| Command | What it does |
|---|---|
| `python -m simulator seed` | Creates locations, riders, drivers, vehicles, assignments |
| `python -m simulator backfill --months 12 …` | Replays historical ride traffic |
| `python -m simulator live` | Generates live traffic through `SIM_API_URL` |
| `python -m simulator reset` | `TRUNCATE ... RESTART IDENTITY CASCADE` on every OLTP table |
| `python -m simulator stats` | Prints per-table row counts |

Simulator environment (`.env`): `SIM_SEED=42`, `SIM_API_URL=http://localhost:8000`,
`SIM_METRICS_PORT=9101`, `SIM_RIDERS=5000`, `SIM_DRIVERS=1000`, `SIM_MONTHS=12`,
`SIM_ACCELERATION=60`. `live` also serves Prometheus-style metrics on `SIM_METRICS_PORT`.

Example: regenerate a small, deterministic dataset and rebuild the warehouse.

```bash
python -m simulator reset
python -m simulator backfill --months 3 --riders 500 --drivers 120 --seed 7
python -m pipeline run
make dbt
```

## Security

| Layer | Mechanism |
|---|---|
| Object storage | public access block, AES256 encryption, versioning on |
| Bucket lifecycle | abort incomplete uploads after 7d; expire old versions after 30d |
| Extractor role | `RidesharePipelineS3Role`: read/write `bronze/*` and `silver/*` only |
| Warehouse role | `RideshareRedshiftS3Role`: `s3:GetObject` on `silver/*` only, prefix-listed |
| COPY authentication | `COPY ... IAM_ROLE '<cluster DefaultIamRoleArn>'`, never inline keys |
| dbt credentials | env vars from `pipeline dbt-env`; none in `profiles.yml` |
| Repository hygiene | `.env` is git-ignored; no password in tracked files |

Production consideration: the emulator does not enforce S3 authorisation
(`FLOCI_SERVICES_S3_ENFORCE_AUTH` is off) and its Redshift security group is metadata only, so
the COPY above proves role association, not the policy document. Treat the emulated network
topology as documentation of intent, not as a control.

## Dependencies

| Module | Purpose |
|---|---|
| `dbt-core` 1.9.5 | Build engine and test runner |
| `dbt-postgres` 1.8.2 | Adapter against the Postgres-backed Redshift emulator |
| `postgres:16-alpine` | OLTP source database and emulator backing store |
| `pipeline` (repo package) | Extract to bronze, COPY into `staging`, resolve the cluster endpoint |
| `boto3` | S3/Redshift/IAM clients used by the pipeline and provisioning |
| `psycopg[binary]` | Warehouse connections for COPY and for `pipeline status` |
| `metabase/metabase:v0.50.21` | Consumer of the `gold` schema |

dbt-core 1.9 is required on Python 3.12: 1.8 pins `logbook`, which has no cp312 wheel; the
1.8.2 postgres plugin runs against core 1.9.

## Installation

```
UberBaridi/
├── dbt/
│   ├── dbt_project.yml
│   ├── profiles.yml
│   ├── macros/
│   │   ├── generate_schema_name.sql
│   │   ├── latest_rows.sql
│   │   ├── seconds_between.sql
│   │   └── test_not_negative.sql
│   ├── models/
│   │   ├── sources.yml
│   │   ├── silver/        (11 views + schema.yml)
│   │   └── gold/          (10 tables + schema.yml)
│   └── tests/
│       ├── assert_daily_rides_grain.sql
│       └── assert_ride_count_matches_staging.sql
├── pipeline/              extract.py, load.py, spec.py, staging.sql
├── simulator/             engine, live, demand, geo, catalog, metrics
└── Makefile
```

Install and build:

```bash
make install                 # venv + requirements-dev.txt + .env
make up && make migrate      # OLTP database
make infra                   # bucket, roles, cluster, rideshare_dw
make seed && make backfill   # data to transform
make pipeline                # bronze + staging
make dbt                     # silver + gold + 60 tests
```

To rebuild only the warehouse layer after a staging reload:

```bash
make dbt
# or, with the environment already exported:
.venv/bin/dbt build --project-dir dbt --profiles-dir dbt
```

## Performance Characteristics

| Metric | Typical value | Notes |
|---|---|---|
| Model count | 21 (11 views, 10 tables) | Confirmed by `dbt parse` |
| Test count | 60 | Generic + 2 singular tests |
| Extract batch size | One CSV per table per run | Only non-empty tables are written |
| Silver query cost | One window pass per view | Not cached; grows with staging history |
| Gold rebuild | Full refresh of 10 tables | Truncate and recreate; no incremental models |
| Default backfill | 5k riders, 1k drivers, 12 months | `--riders`, `--drivers`, `--months` |
| Build threads | 4 | From `profiles.yml` |

Bottlenecks, in order:

- **`latest_rows` over `staging.rides`** is the dominant cost. Staging is append-only, so a
  ride with five extracted versions is scanned five times. The silver view is cheap per query
  but the scan grows with every pipeline run that touches the same ride.
- **`fct_rides` joins five silver models** and both of those views re-scan their staging
  tables, so the fact rebuild multiplies the dedupe cost. It is still a single pass per model
  because each silver view is referenced once.
- **COPY volume** is bounded by the watermark, not the table size, so steady-state pipeline
  runs stay small even as history grows.

No benchmark has been recorded in this repository; the values above are configuration facts and
structural costs, not measurements.

## Development & Testing

```bash
make fmt                                  # ruff format + ruff check --fix
make test                                 # root pytest suite (needs make up/testdb)
make dbt                                  # build + all 60 dbt tests
.venv/bin/dbt build --project-dir dbt --profiles-dir dbt --select silver
.venv/bin/dbt test  --project-dir dbt --profiles-dir dbt --select gold
.venv/bin/dbt docs generate --project-dir dbt --profiles-dir dbt   # make dbt-docs
```

| File | Coverage |
|---|---|
| `dbt/models/silver/schema.yml` | Keys, status enums, `rider_id` relationship |
| `dbt/models/gold/schema.yml` | Keys, FK relationships, enums, non-negative money |
| `dbt/tests/assert_daily_rides_grain.sql` | Exactly one row per `(requested_date, pickup_city)` |
| `dbt/tests/assert_ride_count_matches_staging.sql` | Fact count equals distinct staging rides |
| `dbt/macros/test_not_negative.sql` | Custom generic test used by gold money columns |
| `tests/test_pipeline.py` | DDL parity, watermark predicates, run-id format |
| `tests/test_simulator.py` | History coherence; payments match fares |

Known limitations:

- `slv_drivers.status` accepts only `offline`, `available`, `on_trip`. The OLTP enum also has
  `suspended`, so a suspended driver fails the test until the list is extended.
- Silver views carry `_rn`, an implementation column. Consumers should filter or ignore it;
  it is retained deliberately for auditability.
- Gold models rebuild in full. There is no incremental materialization, so build time tracks
  total history rather than the size of the latest batch.

## Troubleshooting

| Symptom | Likely Cause | Solution |
|---|---|---|
| Cannot connect to `localhost:5439` | `DBT_*` not exported; dynamic port | run `make dbt` |
| `cluster ... not found` | `make infra` never ran | `make infra` |
| `staging.rides` missing | pipeline never loaded | `make pipeline`, then `make dbt` |
| `status` shows `staged = -1` | staging schema missing | `make pipeline` |
| nothing-new message | watermark at the source maximum | expected; add data or reset state |
| `unique` fails on `slv_rides.id` | newer version or ties | inspect `_rn`; rebuild |
| `accepted_values` on `payment_status` | OLTP wrote `pending` | widen the list |
| `not_negative` on `captured_amount` | negative amount | inspect the source row |
| `assert_ride_count_matches_staging` | staging changed after the build | re-run `make dbt` |
| Metabase shows no data | `gold` rebuilt empty | pipeline then dbt; refresh the card |
| slow `latest_rows` | staging history for hot rides | monitor with `make pipeline-status` |

## License

Not applicable - the repository contains no `LICENSE` file, so no license is granted; treat the
project as proprietary until one is added.
