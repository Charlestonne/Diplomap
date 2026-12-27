"""Load raw GDELT mentions files into a typed DuckDB staging table.
One row per article that mentions an event, linked to stg_gdelt_raw by GlobalEventID.

"""

from __future__ import annotations

from pathlib import Path

import duckdb

from warehouse.staging.load_gdelt_raw import create_raw_tables, load_csv_archive, run_cli

# GDELT 2.0 Mentions codebook
MENTION_COLUMNS = [
    ("GlobalEventID", "BIGINT"),
    ("EventTimeDate", "BIGINT"),        # DATEADDED of the event, YYYYMMDDHHMMSS
    ("MentionTimeDate", "BIGINT"),      # when the article was seen, YYYYMMDDHHMMSS
    ("MentionType", "INTEGER"),         # 1 web, 2 citation only, 3 CORE, 4 DTIC, 5 JSTOR, 6 non-textual
    ("MentionSourceName", "VARCHAR"),   # outlet, e.g. lemonde.fr
    ("MentionIdentifier", "VARCHAR"),   # article URL for web mentions
    ("SentenceID", "INTEGER"),
    ("Actor1CharOffset", "INTEGER"),
    ("Actor2CharOffset", "INTEGER"),
    ("ActionCharOffset", "INTEGER"),
    ("InRawText", "INTEGER"),
    ("Confidence", "INTEGER"),          # 10 to 100
    ("MentionDocLen", "INTEGER"),
    ("MentionDocTone", "DOUBLE"),
    ("MentionDocTranslationInfo", "VARCHAR"),
    ("Extras", "VARCHAR"),
]

TABLE_NAME = "stg_gdelt_mention_raw"
REJECTS_TABLE = "stg_gdelt_mention_raw_rejects"


def create_schema(connection: duckdb.DuckDBPyConnection) -> None:
    create_raw_tables(connection, TABLE_NAME, MENTION_COLUMNS, REJECTS_TABLE)


def load_archive(
    connection: duckdb.DuckDBPyConnection,
    archive: Path,
    temporary_dir: Path,
) -> dict[str, int | str]:
    return load_csv_archive(connection, archive, temporary_dir, TABLE_NAME, MENTION_COLUMNS, REJECTS_TABLE)


def main() -> int:
    return run_cli(
        __doc__, Path("data/raw_landing/gdelt_mentions"), "*.mentions.CSV.zip",
        TABLE_NAME, MENTION_COLUMNS, REJECTS_TABLE,
    )


if __name__ == "__main__":
    raise SystemExit(main())
