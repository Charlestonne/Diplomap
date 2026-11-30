# DiploMap dbt project

This project contains the SQL transformations from validated DuckDB staging
tables to the production star schema and its serving views.

The Airflow ingestion tasks remain responsible for downloading sources,
normalizing JSON/HTML, loading staging tables and running the quarantine rules.
dbt starts after those tasks:

```text
stg_country_reference ─┐
stg_leader            ─┤
stg_visit             ─┼─> dbt build ─> dimensions + facts + serving views
stg_gdelt_event       ─┘                 + dbt data tests
```

The project uses the DuckDB adapter. It expects the staging tables to already
exist in the DuckDB file selected by `DBT_DUCKDB_PATH` (or the default
`/data/warehouse/warehouse_build.duckdb`). The `main` schema is used so that
dbt models and the existing Python readers share the same relations.

Run locally after staging has been loaded (same entry point as the Airflow task):

```bash
make dbt-build    # python -m warehouse.dbt_build --database data/warehouse/warehouse_build.duckdb
```

`warehouse/dbt_build.py` runs dbt in two phases with the quality gate in between: phase 1 builds the
dimensions and the candidate facts `stg_fact_gdelt` and `stg_fact_visit` (unresolved keys left NULL), the gate
moves the invalid rows to `quality_quarantine` (rules `gdelt_10..12` and `visit_01..07`), phase 2 builds the facts
from the cleaned candidates, the serving views and their tests. A plain `dbt build` skips the gate: invalid rows
then fail the tests of the facts instead of being dropped silently.

The serving views (`warehouse/views/build_views.py`), `warehouse/dimensions_and_facts/build_facts.py` and the
tests run the SQL of these models directly, through
`warehouse.dbt_build.render_model`: there is no second copy of the transformation SQL.

The production models are full-refresh tables for the current moderate data
volume. Re-running `dbt build` replaces the same relations deterministically;
the upstream Airflow task still performs atomic publication of the completed
DuckDB build file.
