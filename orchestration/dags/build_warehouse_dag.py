"""Build staging and production tables for the warehouse"""

from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, task
from pendulum import datetime

from assets import gdelt_landing, wikidata_landing

# Every task writes the build file; publish_warehouse swaps it in as the published file at the very end.
# The published file is only read (staging copy), never written in place.
BUILD = "/data/warehouse/warehouse_build.duckdb"
FINAL = "/data/warehouse/diplomap.duckdb"


with DAG(
    dag_id="diplomap_build_warehouse",
    start_date=datetime(2024, 12, 17, tz="UTC"),
    schedule=[gdelt_landing, wikidata_landing],
    catchup=False,
    tags=["diplomap", "warehouse"]
) as dag:
    start = EmptyOperator(task_id="start")

    @task(pool="duckdb_writer")
    def start_build_and_copy_staging() -> dict:
        """Start from an empty build file, then copy the stg_* and quality_* tables of the published file into it.

        The ingestion DAGs load the raw and staging tables into the published file. They are copied (definition
        with its constraints, then rows) from a read-only attachment, so the build never writes the published
        file. On a first run the published file does not exist, or holds none of these tables: nothing is copied.
        """
        from pathlib import Path

        import duckdb

        from warehouse.publish import prepare_build_path

        build = prepare_build_path(BUILD, final_path=FINAL)
        copied = []
        if Path(FINAL).is_file():
            with duckdb.connect(str(build)) as connection:
                connection.execute(f"ATTACH '{FINAL}' AS published (READ_ONLY)")
                tables = connection.execute(
                    "SELECT table_name, sql FROM duckdb_tables() "
                    "WHERE database_name = 'published' AND schema_name = 'main' "
                    "AND (table_name LIKE 'stg\\_%' ESCAPE '\\' OR table_name LIKE 'quality\\_%' ESCAPE '\\') "
                    "ORDER BY table_name"
                ).fetchall()
                for table, definition in tables:
                    connection.execute(definition)
                    connection.execute(f'INSERT INTO main."{table}" SELECT * FROM published.main."{table}"')
                    copied.append(table)
                connection.execute("DETACH published")
        return {"build": str(build), "copied_tables": copied}

    @task(pool="duckdb_writer")
    def load_country_reference_task() -> dict:
        from warehouse.duckdb_client import open_database
        from warehouse.staging.country_reference import load_country_reference

        with open_database(BUILD) as connection:
            connection.begin()
            try:
                summary = load_country_reference(connection)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return summary

    @task(pool="duckdb_writer")
    def load_staging_collection_task() -> dict:
        from pathlib import Path

        from warehouse.staging.loader import load_staging_collection

        resolved_root = Path("/data/resolved/wikidata")
        if not resolved_root.is_dir():
            raise RuntimeError(f"Resolved Wikidata directory does not exist: {resolved_root}")
        collections = sorted(
            path
            for path in resolved_root.iterdir()
            if path.is_dir() and (path / "manifest.json").is_file()
        )

        if not collections:
            raise RuntimeError(f"No resolved Wikidata collection found in {resolved_root}")

        return load_staging_collection(
            collection_path=collections[-1],
            database_path=BUILD,
        )

    @task(pool="duckdb_writer")
    def build_gdelt_staging() -> None:
        from pathlib import Path

        import duckdb

        database = Path(BUILD)
        staging_sql = Path("/opt/diplomap/warehouse/staging/build_stg_gdelt_event.sql")
        with duckdb.connect(str(database)) as connection:
            connection.execute(staging_sql.read_text(encoding="utf-8"))
        # stg_gdelt_event is created from stg_gdelt_raw 

    @task(pool="duckdb_writer")
    def run_gdelt_quality_gate() -> None:
        import duckdb
        from pathlib import Path

        from warehouse.quality_gate import quarantine

        database = Path(BUILD)
        with duckdb.connect(str(database)) as connection:
            results = quarantine.run(connection, ["stg_gdelt_event"])
        missing = [result["rule_id"] for result in results if result["status"] == "table_missing"]
        if missing:
            raise RuntimeError(f"GDELT quality gate could not find required tables: {missing}")
        # stg_gdelt_event is cleaned

    @task(pool="duckdb_writer")
    def run_dbt_production_build() -> dict:
        """Build dimensions, facts, serving views and dbt tests in DuckDB."""
        import json
        import os
        import subprocess
        from pathlib import Path

        import yaml

        from warehouse.production_loader import production_summary
        from warehouse.duckdb_client import open_database

        analysis_path = Path("/opt/diplomap/ingestion/config/analysis.yaml")
        analysis = yaml.safe_load(analysis_path.read_text(encoding="utf-8"))
        variables = {
            "analysis_start_date": str(analysis["start_date"]),
            "analysis_end_date": str(analysis["end_date"]),
            "analysis_window_days": int(analysis["window_days"]),
            "cameo_eventcodes_file": "/opt/diplomap/DB/CAMEO.eventcodes.txt",
        }
        environment = {
            **os.environ,
            "DBT_DUCKDB_PATH": BUILD,
        }
        command = [
            "dbt", "build",
            "--project-dir", "/opt/diplomap/dbt",
            "--profiles-dir", "/opt/diplomap/dbt",
            "--target", "warehouse",
            "--target-path", "/tmp/diplomap-dbt-target",
            "--log-path", "/tmp/diplomap-dbt-logs",
            "--vars", json.dumps(variables),
        ]
        subprocess.run(command, check=True, env=environment)
        with open_database(BUILD) as connection:
            return production_summary(connection)

    @task(pool="duckdb_writer")
    def validate_production_warehouse() -> dict:
        from pathlib import Path

        from warehouse.duckdb_client import open_database
        from warehouse.production_loader import production_summary

        database = Path(BUILD)
        required_tables = {
            "dim_country",
            "dim_date",
            "dim_event_type",
            "dim_leader",
            "fact_visit",
            "fact_gdelt_event",
        }
        required_views = {"v_visit_event", "v_kpi_visit"}
        with open_database(database) as connection:
            existing_tables = {
                row[0]
                for row in connection.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'main'"
                ).fetchall()
            }
            missing_tables = sorted(required_tables - existing_tables)
            if missing_tables:
                raise RuntimeError(f"Production tables are missing: {missing_tables}")

            existing_views = {
                row[0]
                for row in connection.execute(
                    "SELECT table_name FROM information_schema.views "
                    "WHERE table_schema = 'main'"
                ).fetchall()
            }
            missing_views = sorted(required_views - existing_views)
            if missing_views:
                raise RuntimeError(f"Production views are missing: {missing_views}")

            summary = production_summary(connection)
            if any(count < 0 for count in summary.values()):
                raise RuntimeError(f"Invalid production row counts: {summary}")

        return summary

    @task
    def sync_graph() -> dict:
        """Project the build file into Neo4j (read-only), so the graph matches the warehouse about to be published."""
        import os

        import duckdb
        from neo4j import GraphDatabase

        from warehouse.diplomatic_graph.sync import sync

        auth = (os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"])
        with duckdb.connect(BUILD, read_only=True) as connection, \
                GraphDatabase.driver(os.environ.get("NEO4J_URI", "bolt://neo4j:7687"), auth=auth) as driver:
            return sync(connection, driver)

    @task(pool="duckdb_writer")
    def publish() -> str:
        """Last step: atomic swap of the build file as the published file. Every connection to it is closed."""
        from warehouse.publish import publish_warehouse

        return str(publish_warehouse(BUILD, FINAL))

    finish = EmptyOperator(task_id="finish")

    build_start = start_build_and_copy_staging()
    staging_collection = load_staging_collection_task()
    country_reference = load_country_reference_task()
    gdelt_staging = build_gdelt_staging()
    gdelt_quality_gate = run_gdelt_quality_gate()
    production = run_dbt_production_build()
    production_validation = validate_production_warehouse()
    graph = sync_graph()
    published = publish()

    # Existing GDELT path, on the build file
    start >> build_start >> [staging_collection, country_reference]
    staging_collection >> gdelt_staging
    gdelt_staging >> gdelt_quality_gate
    [country_reference, gdelt_quality_gate] >> production
    production >> production_validation >> graph >> published >> finish
