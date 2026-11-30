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

Run locally after staging has been loaded:

```bash
DBT_DUCKDB_PATH=data/warehouse/warehouse_build.duckdb \
  .venv/bin/dbt build --project-dir dbt --profiles-dir dbt --target warehouse \
  --vars '{"analysis_start_date":"2025-01-01","analysis_end_date":"2025-06-30","analysis_window_days":15,"cameo_eventcodes_file":"DB/CAMEO.eventcodes.txt"}'
```

The production models are full-refresh tables for the current moderate data
volume. Re-running `dbt build` replaces the same relations deterministically;
the upstream Airflow task still performs atomic publication of the completed
DuckDB build file.
