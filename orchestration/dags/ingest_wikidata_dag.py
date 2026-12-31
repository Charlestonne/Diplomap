"""Airflow graph for the Wikidata leaders and countries pipeline"""

from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, task
from pendulum import datetime

from assets import wikipedia_landing, wikidata_landing


with DAG(
    dag_id="diplomap_ingest_wikidata",
    start_date=datetime(2024, 12, 17, tz="UTC"),
    schedule=wikipedia_landing,
    catchup=False,
    tags=["diplomap", "ingestion", "wikidata"],
) as dag:
    start = EmptyOperator(task_id="start")

    @task
    def prepare_visit_input() -> str:
        import json
        from pathlib import Path

        from ingestion.wikipedia_trips.config import load_analysis_period

        wikipedia_root = Path("/data/date_normalized/wikipedia")
        # Outputs are stored under <language>/<page id>/<revision>/<year>/<start>_<end>/. Older
        # runs leave other periods and revisions behind: keep only the current analysis period
        # and the latest captured revision of each page, or their visits would be mixed in.
        analysis_start, analysis_end = load_analysis_period(
            Path("/opt/diplomap/ingestion/config/analysis.yaml")
        )
        period = f"{analysis_start}_{analysis_end}"
        candidates = [
            path
            for path in wikipedia_root.rglob("visits.json")
            if "qid_resolved" in path.parts and "_combined" not in path.parts
        ]
        latest_revision = {}
        for path in candidates:
            language, page_id, revision = path.relative_to(wikipedia_root).parts[:3]
            key = (language, page_id)
            latest_revision[key] = max(latest_revision.get(key, 0), int(revision))
        visit_files = sorted(
            path
            for path in candidates
            if path.relative_to(wikipedia_root).parts[4] == period
            and int(path.relative_to(wikipedia_root).parts[2])
            == latest_revision[tuple(path.relative_to(wikipedia_root).parts[:2])]
        )
        if not visit_files:
            raise RuntimeError(f"No QID-resolved Wikipedia visits found for the period {period}")

        visits_by_identity = {}
        for visits_file in visit_files:
            records = json.loads(visits_file.read_text(encoding="utf-8"))
            if not isinstance(records, list):
                raise ValueError(f"Expected a JSON array in {visits_file}")
            for record in records:
                identity = (
                    record.get("wiki_page_id"),
                    record.get("wiki_revision_id"),
                    record.get("source_table_index"),
                    record.get("source_row_index"),
                )
                visits_by_identity[identity] = record

        combined_directory = wikipedia_root / "_combined" / "qid_resolved"
        combined_directory.mkdir(parents=True, exist_ok=True)
        visits_path = combined_directory / "visits.json"
        visits_path.write_text(
            json.dumps(list(visits_by_identity.values()), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return str(visits_path)

    @task
    def collect_raw_wikidata(visits_path: str) -> str:
        from pathlib import Path

        from ingestion.wikidata_leaders.ingestion_pipeline import collect_wikidata_from_visits

        collection = collect_wikidata_from_visits(
            visits_path,
            output=Path("/data/raw_landing/wikidata"),
            inventory=Path("/opt/diplomap/ingestion/config/leaders.yaml"),
        )
        return str(collection)

    @task
    def normalize_wikidata_collection(raw_collection_path: str) -> str:
        from pathlib import Path

        from ingestion.wikidata_leaders.ingestion_pipeline import normalize_saved_wikidata_collection

        collection = normalize_saved_wikidata_collection(
            raw_collection_path,
            output=Path("/data/normalized/wikidata"),
        )
        return str(collection)

    @task(outlets=[wikidata_landing])
    def resolve_wikidata_entities(normalized_collection_path: str, visits_path: str) -> str:
        from pathlib import Path

        from ingestion.wikidata_leaders.ingestion_pipeline import resolve_normalized_wikidata_collection

        collection = resolve_normalized_wikidata_collection(
            normalized_collection_path,
            visits_path,
            inventory=Path("/opt/diplomap/ingestion/config/leaders.yaml"),
            output=Path("/data/resolved/wikidata"),
        )
        return str(collection)

    finish = EmptyOperator(task_id="finish")
    visits = prepare_visit_input()
    raw_collection = collect_raw_wikidata(visits)
    normalized_collection = normalize_wikidata_collection(raw_collection)
    resolved_collection = resolve_wikidata_entities(normalized_collection, visits)
    start >> visits >> raw_collection >> normalized_collection >> resolved_collection >> finish
