"""Build staging and production tables for the warehouse"""

from datetime import timedelta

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

        They are copied (definition with its constraints, then rows) from a read-only attachment, so the build never
        writes the published file. On a first run the published file does not exist, or holds none of these tables:
        nothing is copied. The raw GDELT tables are not copied: they live in the landing file, read in place by the
        staging tasks. A published file from before the landing file still holds them: they are moved there once.
        """
        from pathlib import Path

        import duckdb

        from warehouse.landing import LANDING_DATABASE, RAW_TABLES, move_raw_tables_to_landing
        from warehouse.publish import prepare_build_path

        moved = move_raw_tables_to_landing(Path(FINAL), LANDING_DATABASE)
        if moved:
            print(f"Raw tables moved from the published warehouse to {LANDING_DATABASE}: {moved}")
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
                    if table in RAW_TABLES:
                        continue
                    connection.execute(definition)
                    connection.execute(f'INSERT INTO main."{table}" SELECT * FROM published.main."{table}"')
                    copied.append(table)
                connection.execute("DETACH published")
        return {"build": str(build), "copied_tables": copied, "moved_to_landing": moved}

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

        from warehouse.landing import raw_tables

        database = Path(BUILD)
        staging_sql = Path("/opt/diplomap/warehouse/staging/build_stg_gdelt_event.sql")
        # stg_gdelt_event is created from stg_gdelt_raw, read in place from the landing file.
        with duckdb.connect(str(database)) as connection, raw_tables(connection):
            connection.execute(staging_sql.read_text(encoding="utf-8"))

    @task(pool="duckdb_writer")
    def run_gdelt_quality_gate() -> None:
        import duckdb
        from pathlib import Path

        from warehouse.landing import raw_tables
        from warehouse.quality_gate import quarantine

        database = Path(BUILD)
        # The raw tables are attached for the GDELT indicators (stg_gdelt_raw_daily), computed at the end of the run.
        with duckdb.connect(str(database)) as connection, raw_tables(connection):
            results = quarantine.run(connection, ["stg_gdelt_event"])
        missing = [result["rule_id"] for result in results if result["status"] == "table_missing"]
        if missing:
            raise RuntimeError(f"GDELT quality gate could not find required tables: {missing}")
        # stg_gdelt_event is cleaned

    @task(
        pool="duckdb_writer",
        retries=2,
        retry_delay=timedelta(minutes=2),
    )
    def classify_gdelt_articles() -> dict:
        """Classify the articles of the events in a visit window and checkpoint decisions outside the build file."""
        import os
        from pathlib import Path

        from ingestion.article_relevance.warehouse_filter import (
            DEFAULT_CACHE_DATABASE,
            DEFAULT_CLASSIFICATION_WORKERS,
            DEFAULT_FETCH_WORKERS,
            DEFAULT_MAX_ARTICLES_PER_EVENT,
            classify_staging_articles,
        )

        summary = classify_staging_articles(
            database_path=Path(BUILD),
            cache_database_path=DEFAULT_CACHE_DATABASE,
            base_url=os.environ.get(
                "DIPLOMAP_OLLAMA_URL",
                "http://host.docker.internal:11434",
            ),
            model=os.environ.get("DIPLOMAP_OLLAMA_MODEL", "qwen3.5:4b"),
            fetch_delay_seconds=float(
                os.environ.get("DIPLOMAP_ARTICLE_FETCH_DELAY", "1.0")
            ),
            fetch_workers=int(
                os.environ.get(
                    "DIPLOMAP_ARTICLE_FETCH_WORKERS",
                    str(DEFAULT_FETCH_WORKERS),
                )
            ),
            classification_workers=int(
                os.environ.get(
                    "DIPLOMAP_ARTICLE_CLASSIFY_WORKERS",
                    str(DEFAULT_CLASSIFICATION_WORKERS),
                )
            ),
            max_articles_per_event=int(
                os.environ.get(
                    "DIPLOMAP_ARTICLE_MAX_PER_EVENT",
                    str(DEFAULT_MAX_ARTICLES_PER_EVENT),
                )
            ),
        )
        print(f"Article relevance summary: {summary}")
        return summary

    @task(pool="duckdb_writer")
    def build_gdelt_mention_staging() -> None:
        """Build stg_gdelt_mention after the gate, so that mentions of quarantined events are left out, then check it."""
        from pathlib import Path

        import duckdb

        from warehouse.landing import raw_tables
        from warehouse.quality_gate import quarantine

        mention_sql = Path("/opt/diplomap/warehouse/staging/build_stg_gdelt_mention.sql")
        with duckdb.connect(BUILD) as connection:
            # stg_gdelt_mention_raw is read in place from the landing file.
            with raw_tables(connection):
                connection.execute(mention_sql.read_text(encoding="utf-8"))
            results = quarantine.run(connection, ["stg_gdelt_mention"])
        missing = [result["rule_id"] for result in results if result["status"] == "table_missing"]
        if missing:
            raise RuntimeError(f"GDELT mention quality gate could not find required tables: {missing}")

    @task(pool="duckdb_writer")
    def load_production_warehouse() -> dict:
        from warehouse.production_loader import load_production

        return load_production(database_path=BUILD)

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
            "article_relevance_cache",
            "event_article",
            "event_relevance",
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

    @task(pool="duckdb_writer")
    def load_gdelt_fact() -> None:
        from pathlib import Path

        import duckdb

        from warehouse.quality_gate import quarantine

        database = Path(BUILD)
        candidate_sql = Path("/opt/diplomap/warehouse/dimensions_and_facts/fact_gdelt.sql")
        required_tables = {
            "dim_country",
            "dim_date",
            "dim_event_type",
            "fact_gdelt_event",
            "article_relevance_cache",
            "event_article",
            "event_relevance",
        }
        with duckdb.connect(str(database)) as connection:
            existing = {
                row[0]
                for row in connection.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'main'"
                ).fetchall()
            }
            missing = sorted(required_tables - existing)
            if missing:
                raise RuntimeError(
                    "The GDELT fact load requires prepared dimensions and schema; "
                    f"missing tables: {missing}"
                )
            undecided_events = connection.execute(
                """
                SELECT count(DISTINCT a.gdelt_event_id)
                FROM event_article AS a
                WHERE NOT EXISTS (
                    SELECT 1 FROM event_relevance AS r WHERE r.gdelt_event_id = a.gdelt_event_id
                )
                """
            ).fetchone()[0]
            if undecided_events:
                raise RuntimeError(
                    f"Cannot load GDELT fact: {undecided_events} events with articles have no event decision"
                )
            connection.execute(candidate_sql.read_text(encoding="utf-8")) # stg_fact_gdelt is created from stg_gdelt_event
            results = quarantine.run(connection, ["stg_fact_gdelt"]) # stg_fact_gdelt is cleaned
            missing_candidate = [
                result["rule_id"]
                for result in results
                if result["status"] == "table_missing"
            ]
            if missing_candidate:
                raise RuntimeError("The fact candidate table was not created")
            connection.begin()
            try:
                connection.execute("DELETE FROM fact_gdelt_event")
                connection.execute(
                    """
                    INSERT INTO fact_gdelt_event
                    SELECT gdelt_event_id, resolved_date_key, actor1_country_key,
                           actor2_country_key, event_type_key, source_url,
                           goldstein_scale, avg_tone, num_mentions, media_count, weight
                    FROM stg_fact_gdelt
                    """
                )
                expected_rows = connection.execute(
                    "SELECT count(*) FROM stg_fact_gdelt"
                ).fetchone()[0]
                actual_rows = connection.execute(
                    "SELECT count(*) FROM fact_gdelt_event"
                ).fetchone()[0]
                duplicate_ids = connection.execute(
                    """
                    SELECT count(*)
                    FROM (
                        SELECT gdelt_event_id
                        FROM fact_gdelt_event
                        GROUP BY gdelt_event_id
                        HAVING count(*) > 1
                    )
                    """
                ).fetchone()[0]
                if actual_rows != expected_rows or duplicate_ids:
                    raise RuntimeError(
                        f"Fact row-count check failed: expected {expected_rows}, "
                        f"loaded {actual_rows}, duplicate ids {duplicate_ids}"
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    @task(pool="duckdb_writer")
    def build_serving_views() -> None:
        from warehouse.duckdb_client import open_database
        from warehouse.views.build_views import build_views

        with open_database(BUILD) as connection:
            connection.begin()
            try:
                build_views(connection)
                connection.commit()
            except Exception:
                connection.rollback()
                raise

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
    gdelt_mention_staging = build_gdelt_mention_staging()
    article_relevance = classify_gdelt_articles()
    production = load_production_warehouse()
    gdelt_fact = load_gdelt_fact()
    serving_views = build_serving_views()
    production_validation = validate_production_warehouse()
    graph = sync_graph()
    published = publish()

    # Existing GDELT path, on the build file
    start >> build_start >> [staging_collection, country_reference]
    staging_collection >> gdelt_staging
    # The fact needs both media_count (stg_gdelt_mention) and the LLM decisions. The LLM only classifies events in a
    # visit window, so it runs once production has loaded dim_country and fact_visit.
    gdelt_staging >> gdelt_quality_gate >> gdelt_mention_staging
    [country_reference, gdelt_mention_staging] >> production
    production >> article_relevance >> gdelt_fact
    gdelt_fact >> serving_views >> production_validation >> graph >> published >> finish
