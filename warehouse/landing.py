"""The landing file: the raw GDELT tables, kept outside the published warehouse.

The ingestion DAG loads the GDELT archives into LANDING_DATABASE. The build reads them from there, attached read-only,
to rebuild stg_gdelt_event and stg_gdelt_mention; it never copies them. The published warehouse then holds only the
staging, production and serving tables, and a build no longer rewrites some 100 million raw rows each time.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb


LANDING_DATABASE = Path("/data/warehouse/landing.duckdb")
RAW_TABLES = (
    "stg_gdelt_raw",
    "stg_gdelt_raw_rejects",
    "stg_gdelt_mention_raw",
    "stg_gdelt_mention_raw_rejects",
)
LANDING_ALIAS = "landing"


def _quoted(path: Path) -> str:
    return str(path).replace("'", "''")


def _main_tables(connection: duckdb.DuckDBPyConnection, database: str) -> dict[str, str]:
    """Tables of database.main, with the SQL that creates them."""
    return dict(
        connection.execute(
            "SELECT table_name, sql FROM duckdb_tables() WHERE database_name = ? AND schema_name = 'main'",
            [database],
        ).fetchall()
    )


@contextmanager
def raw_tables(
    connection: duckdb.DuckDBPyConnection,
    landing_path: Path = LANDING_DATABASE,
) -> Iterator[list[str]]:
    """Make the raw tables of the landing file readable under their own names, for the duration of the block.

    The landing file is attached read-only and each raw table it holds gets a temporary view of the same name, so the
    staging SQL (FROM stg_gdelt_raw ...) runs unchanged. Yields the names of the raw tables found.
    """
    if not landing_path.is_file():
        raise FileNotFoundError(
            f"Landing file does not exist: {landing_path}. Run diplomap_ingest_gdelt first."
        )
    connection.execute(f"ATTACH '{_quoted(landing_path)}' AS {LANDING_ALIAS} (READ_ONLY)")
    found = [table for table in RAW_TABLES if table in _main_tables(connection, LANDING_ALIAS)]
    try:
        for table in found:
            connection.execute(
                f'CREATE OR REPLACE TEMP VIEW "{table}" AS SELECT * FROM {LANDING_ALIAS}.main."{table}"'
            )
        yield found
    finally:
        for table in found:
            connection.execute(f'DROP VIEW IF EXISTS temp.main."{table}"')
        connection.execute(f"DETACH {LANDING_ALIAS}")


def move_raw_tables_to_landing(
    published_path: Path,
    landing_path: Path = LANDING_DATABASE,
) -> list[str]:
    """Copy into the landing file the raw tables that an older published warehouse still holds.

    Before the landing file existed, the ingestion DAG loaded the raw tables into the published warehouse. A table the
    landing file already holds is left alone, so the copy runs once and never overwrites a newer load. The published
    file is only read; the next build publishes a warehouse without these tables. Returns the tables copied.
    """
    if not published_path.is_file():
        return []
    copied = []
    landing_path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(landing_path)) as connection:
        connection.execute(f"ATTACH '{_quoted(published_path)}' AS published (READ_ONLY)")
        try:
            published = _main_tables(connection, "published")
            existing = _main_tables(connection, connection.execute("SELECT current_database()").fetchone()[0])
            for table in RAW_TABLES:
                if table not in published or table in existing:
                    continue
                connection.begin()
                try:
                    connection.execute(published[table])
                    connection.execute(f'INSERT INTO main."{table}" SELECT * FROM published.main."{table}"')
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
                copied.append(table)
        finally:
            connection.execute("DETACH published")
    return copied
