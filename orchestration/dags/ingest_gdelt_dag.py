"""Download a GDELT analysis period and load its archives into raw staging."""

from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, Param, task
from pendulum import datetime

from assets import gdelt_landing


with DAG(
    dag_id="diplomap_ingest_gdelt",
    start_date=datetime(2024, 12, 17, tz="UTC"),
    schedule=None,
    catchup=False,
    params={
        "start_date": Param(
            "2024-12-17",
            type="string",
            format="date",
            description="First UTC export day, including the 15-day pre-analysis window",
        ),
        "end_date": Param(
            "2025-03-14",
            type="string",
            format="date",
            description="Last export day: analysis/post-window end plus the 30-day reporting allowance",
        ),
    },
    tags=["diplomap", "ingestion"],
) as dag:
    start = EmptyOperator(task_id="start")

    @task
    def download_gdelt_range(start_date: str, end_date: str) -> None:
        from datetime import date
        from pathlib import Path

        from ingestion.gdelt_events.downloader import (
            download_range,
            iter_days,
            write_manifest,
        )

        output_dir = Path("/data/raw_landing/gdelt")
        first_day = date.fromisoformat(start_date)
        last_day = date.fromisoformat(end_date)
        expected_days = {day.isoformat() for day in iter_days(first_day, last_day)}
        rows = download_range(output_dir, first_day, last_day, overwrite=False)
        write_manifest(output_dir, rows)
        if not rows:
            raise RuntimeError(f"No GDELT export was found for {first_day}..{last_day}")
        # rows come from GDELT's catalog: a day without rows is a source outage (e.g. 2025-06-14 18:00 to
        # 2025-07-02), nothing to retry. Warn and go on; the KPIs flag the affected visits as low volume.
        downloaded_days = {str(row["date_utc"]) for row in rows}
        missing_days = sorted(expected_days - downloaded_days)
        if missing_days:
            print(f"WARNING: GDELT published no export for {len(missing_days)} UTC date(s): {missing_days}")
        failures = [row for row in rows if not row["integrity_ok"]]
        if failures:
            raise RuntimeError(f"{len(failures)} GDELT archive(s) failed integrity checks")

    @task(outlets=[gdelt_landing], pool="duckdb_writer")
    def load_gdelt_raw(start_date: str, end_date: str) -> None:
        import tempfile
        from datetime import date
        from pathlib import Path

        import duckdb

        from ingestion.gdelt_events.downloader import iter_days
        from warehouse.staging import load_gdelt_raw as loader

        raw_dir = Path("/data/raw_landing/gdelt")
        database = Path("/data/warehouse/diplomap.duckdb")
        first_day = date.fromisoformat(start_date)
        last_day = date.fromisoformat(end_date)
        archives = []
        for day in iter_days(first_day, last_day):
            day_dir = raw_dir / day.isoformat()
            archives.extend(day_dir.glob("*.export.CSV.zip")) # Add all CSV zip files for the day
        archives.sort()
        if not archives:
            raise RuntimeError(f"No GDELT archives found for {first_day}..{last_day}")

        database.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(str(database)) as connection:
            loader.create_schema(connection)
            # temporary directory is used to extract the zip files, which are deleted after loading
            with tempfile.TemporaryDirectory(prefix="gdelt_load_") as temporary:
                for archive in archives:
                    loader.load_archive(connection, archive, Path(temporary))

    finish = EmptyOperator(task_id="finish")
    start >> download_gdelt_range(
        "{{ params.start_date }}", "{{ params.end_date }}"
    ) >> load_gdelt_raw("{{ params.start_date }}", "{{ params.end_date }}") >> finish
