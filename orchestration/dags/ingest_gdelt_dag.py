"""Download a GDELT analysis period and load its archives into the raw tables of the landing file.

Event exports and mentions files are downloaded over the same days: the end date already includes the 30-day
reporting allowance, which also bounds the mentions kept for an event.
"""

from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, Param, task
from pendulum import datetime

from assets import gdelt_landing


def download_checked(kind: str, output_dir: str, start_date: str, end_date: str) -> None:
    """Download one kind of GDELT file and fail on a missing day or a corrupt archive.

    Days of a known source outage (downloader.KNOWN_SOURCE_GAPS) have no file to download: they are logged,
    not treated as a failure.
    """
    from datetime import date
    from pathlib import Path

    from ingestion.gdelt_events.downloader import (
        download_range,
        missing_days,
        write_manifest,
    )

    directory = Path(output_dir)
    first_day = date.fromisoformat(start_date)
    last_day = date.fromisoformat(end_date)
    rows = download_range(directory, first_day, last_day, overwrite=False, kind=kind)
    write_manifest(directory, rows, kind)
    if not rows:
        raise RuntimeError(f"No GDELT {kind} file was found for {first_day}..{last_day}")
    unexpected, known_gaps = missing_days(first_day, last_day, rows)
    if known_gaps:
        print(f"Known GDELT source gap, no {kind} file for UTC dates: {known_gaps}")
    if unexpected:
        raise RuntimeError(f"No GDELT {kind} files found for UTC dates: {unexpected}")
    failures = [row for row in rows if not row["integrity_ok"]]
    if failures:
        raise RuntimeError(f"{len(failures)} GDELT {kind} archive(s) failed integrity checks")


def load_landed(loader_module: str, raw_dir: str, archive_pattern: str, start_date: str, end_date: str) -> None:
    """Load the landed archives of the period into the raw table of a warehouse.staging loader module.

    The raw tables live in the landing file (warehouse/landing.py), not in the published warehouse: the build reads
    them in place and never copies them.
    """
    import importlib
    import tempfile
    from datetime import date
    from pathlib import Path

    import duckdb

    from ingestion.gdelt_events.downloader import iter_days
    from warehouse.landing import LANDING_DATABASE

    loader = importlib.import_module(loader_module)
    database = LANDING_DATABASE
    first_day = date.fromisoformat(start_date)
    last_day = date.fromisoformat(end_date)
    archives = []
    for day in iter_days(first_day, last_day):
        archives.extend((Path(raw_dir) / day.isoformat()).glob(archive_pattern))
    archives.sort()
    if not archives:
        raise RuntimeError(f"No {archive_pattern} archives found for {first_day}..{last_day}")

    database.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(database)) as connection:
        loader.create_schema(connection)
        # temporary directory is used to extract the zip files, which are deleted after loading
        with tempfile.TemporaryDirectory(prefix="gdelt_load_") as temporary:
            for archive in archives:
                loader.load_archive(connection, archive, Path(temporary))


with DAG(
    dag_id="diplomap_ingest_gdelt",
    start_date=datetime(2024, 12, 1, tz="UTC"),
    schedule=None,
    catchup=False,
    params={
        "start_date": Param(
            "2024-12-01",
            type="string",
            format="date",
            description="First UTC export day, including the 15-day pre-analysis window",
        ),
        "end_date": Param(
            "2025-03-29",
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
        download_checked("export", "/data/raw_landing/gdelt", start_date, end_date)

    @task
    def download_gdelt_mentions_range(start_date: str, end_date: str) -> None:
        download_checked("mentions", "/data/raw_landing/gdelt_mentions", start_date, end_date)

    @task(pool="duckdb_writer")
    def load_gdelt_raw(start_date: str, end_date: str) -> None:
        load_landed("warehouse.staging.load_gdelt_raw", "/data/raw_landing/gdelt", "*.export.CSV.zip",
                    start_date, end_date)

    # Emits the landing asset: the warehouse is told GDELT has landed once both events and mentions are loaded.
    @task(outlets=[gdelt_landing], pool="duckdb_writer")
    def load_gdelt_mention_raw(start_date: str, end_date: str) -> None:
        load_landed("warehouse.staging.load_gdelt_mention_raw", "/data/raw_landing/gdelt_mentions",
                    "*.mentions.CSV.zip", start_date, end_date)

    period = ("{{ params.start_date }}", "{{ params.end_date }}")
    finish = EmptyOperator(task_id="finish")
    exports_loaded = load_gdelt_raw(*period)
    mentions_landed = download_gdelt_mentions_range(*period)
    start >> download_gdelt_range(*period) >> exports_loaded
    start >> mentions_landed
    [exports_loaded, mentions_landed] >> load_gdelt_mention_raw(*period) >> finish
