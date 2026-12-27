"""Tests for the raw GDELT mentions loader (warehouse/staging/load_gdelt_mention_raw.py).

Run from the repository root:

    pytest warehouse/tests/test_load_gdelt_mention_raw.py

Requires: duckdb, psutil, pytest.

What is tested, on an archive built from a real mentions line of 10 Feb 2025 (2 good rows, 2 bad ones):
1. The 16 columns are read with their types, and every row records its archive (source_file).
2. Loading the same file twice gives the same rows (no duplicates).
3. Unreadable lines land in stg_gdelt_mention_raw_rejects with a reason.
"""

import zipfile
from pathlib import Path

import duckdb

from warehouse.staging import load_gdelt_mention_raw as loader

# First line of 20250210000000.mentions.CSV, untouched.
REAL = [
    "1225551660", "20250210000000", "20250210000000", "1", "ashleycountyledger.com",
    "https://www.ashleycountyledger.com/news/national/germanys-scholz-merz-clash-over-far-right-afd-in-election-debate/"
    "article_ca1edd74-5b0b-5593-be1a-9f37fe264c38.html",
    "5", "780", "-1", "855", "1", "100", "4108", "-7.28571428571429", "", "",
]
ARCHIVE = "20250210000000.mentions.CSV.zip"


def make_archive(directory: Path) -> Path:
    other_outlet = REAL[:4] + ["lemonde.fr", "https://www.lemonde.fr/a"] + REAL[6:]
    truncated = REAL[:10]
    bad_time = REAL[:2] + ["not_a_timestamp"] + REAL[3:]
    lines = ["\t".join(row) for row in (REAL, truncated, bad_time, other_outlet)]
    day = directory / "2025-02-10"
    day.mkdir(parents=True)
    path = day / ARCHIVE
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("20250210000000.mentions.CSV", "\n".join(lines) + "\n")
    return path


def test_columns_are_typed_and_carry_their_archive(tmp_path):
    archive = make_archive(tmp_path / "raw")
    connection = duckdb.connect()
    loader.create_schema(connection)

    loader.load_archive(connection, archive, tmp_path)

    columns = [row[0] for row in connection.execute("DESCRIBE stg_gdelt_mention_raw").fetchall()]
    assert columns == [name for name, _ in loader.MENTION_COLUMNS] + ["source_file"]
    row = connection.execute(
        """
        SELECT GlobalEventID, MentionTimeDate, MentionType, MentionSourceName, Confidence,
               MentionDocTone, MentionDocTranslationInfo, source_file
        FROM stg_gdelt_mention_raw
        WHERE MentionSourceName = 'ashleycountyledger.com'
        """
    ).fetchall()
    assert row == [(1225551660, 20250210000000, 1, "ashleycountyledger.com", 100, -7.28571428571429, None, ARCHIVE)]


def test_reload_is_idempotent_and_keeps_rejects(tmp_path):
    archive = make_archive(tmp_path / "raw")
    connection = duckdb.connect(str(tmp_path / "db.duckdb"))
    loader.create_schema(connection)

    first = loader.load_archive(connection, archive, tmp_path)
    second = loader.load_archive(connection, archive, tmp_path)

    outlets = connection.execute(
        "SELECT MentionSourceName FROM stg_gdelt_mention_raw ORDER BY 1"
    ).fetchall()
    assert outlets == [("ashleycountyledger.com",), ("lemonde.fr",)]
    assert first == second == {
        "file": ARCHIVE, "raw_rows": 4, "loaded_rows": 2, "read_errors": 2,
    }

    rejects = connection.execute(
        "SELECT file_name, reject_line FROM stg_gdelt_mention_raw_rejects ORDER BY 2"
    ).fetchall()
    assert rejects == [(ARCHIVE, 2), (ARCHIVE, 3)]
    reasons = connection.execute("SELECT reject_reason FROM stg_gdelt_mention_raw_rejects").fetchall()
    assert all(reason[0] for reason in reasons)
