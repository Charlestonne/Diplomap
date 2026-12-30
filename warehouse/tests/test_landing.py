"""Tests for the landing file of the raw GDELT tables (warehouse/landing.py).

Run from the repository root:

    pytest warehouse/tests/test_landing.py

What is tested:
1. raw_tables makes the raw tables of the landing file readable under their own names, and only during the block.
2. A table built from them stays in the build file once the landing file is detached.
3. A missing landing file fails with a clear error.
4. move_raw_tables_to_landing copies the raw tables of an older published warehouse once, never overwrites a newer
   load, leaves the published file untouched and ignores the other tables.
"""

from pathlib import Path

import duckdb
import pytest

from warehouse.landing import RAW_TABLES, move_raw_tables_to_landing, raw_tables


def _write(path: Path, statements: str) -> None:
    with duckdb.connect(str(path)) as connection:
        connection.execute(statements)


def _rows(path: Path, sql: str) -> list[tuple]:
    with duckdb.connect(str(path), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def test_raw_tables_are_readable_only_inside_the_block(tmp_path: Path) -> None:
    landing = tmp_path / "landing.duckdb"
    _write(landing, "CREATE TABLE stg_gdelt_raw AS SELECT 1 AS GlobalEventID")
    build = tmp_path / "build.duckdb"

    with duckdb.connect(str(build)) as connection:
        with raw_tables(connection, landing) as found:
            assert found == ["stg_gdelt_raw"]
            connection.execute("CREATE TABLE stg_gdelt_event AS SELECT GlobalEventID FROM stg_gdelt_raw")
        assert connection.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'stg_gdelt_raw'"
        ).fetchone()[0] == 0
        databases = connection.execute("SELECT database_name FROM duckdb_databases()").fetchall()
        assert "landing" not in {row[0] for row in databases}

    assert _rows(build, "SELECT * FROM stg_gdelt_event") == [(1,)]


def test_raw_tables_requires_the_landing_file(tmp_path: Path) -> None:
    with duckdb.connect(str(tmp_path / "build.duckdb")) as connection:
        with pytest.raises(FileNotFoundError, match="diplomap_ingest_gdelt"):
            with raw_tables(connection, tmp_path / "missing.duckdb"):
                pass


def test_raw_tables_of_an_old_published_warehouse_move_once(tmp_path: Path) -> None:
    published = tmp_path / "diplomap.duckdb"
    _write(
        published,
        """
        CREATE TABLE stg_gdelt_raw (GlobalEventID BIGINT NOT NULL, source_file VARCHAR);
        INSERT INTO stg_gdelt_raw VALUES (1, 'a.zip'), (2, 'a.zip');
        CREATE TABLE stg_gdelt_mention_raw AS SELECT 1 AS GlobalEventID;
        CREATE TABLE stg_gdelt_event AS SELECT 1 AS gdelt_event_id;
        """,
    )
    landing = tmp_path / "landing.duckdb"
    # The landing file already holds a newer load of the mentions: it is not overwritten.
    _write(landing, "CREATE TABLE stg_gdelt_mention_raw AS SELECT 1 AS GlobalEventID UNION ALL SELECT 2")

    assert move_raw_tables_to_landing(published, landing) == ["stg_gdelt_raw"]
    assert move_raw_tables_to_landing(published, landing) == []

    assert _rows(landing, "SELECT * FROM stg_gdelt_raw ORDER BY 1") == [(1, "a.zip"), (2, "a.zip")]
    assert _rows(landing, "SELECT count(*) FROM stg_gdelt_mention_raw") == [(2,)]
    # The definition is copied with its constraints, and only raw tables move.
    with duckdb.connect(str(landing)) as connection:
        with pytest.raises(duckdb.ConstraintException):
            connection.execute("INSERT INTO stg_gdelt_raw VALUES (NULL, 'b.zip')")
        tables = {row[0] for row in connection.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    assert tables <= set(RAW_TABLES)
    assert _rows(published, "SELECT count(*) FROM stg_gdelt_raw") == [(2,)]


def test_no_published_warehouse_moves_nothing(tmp_path: Path) -> None:
    assert move_raw_tables_to_landing(tmp_path / "diplomap.duckdb", tmp_path / "landing.duckdb") == []
    assert not (tmp_path / "landing.duckdb").exists()
