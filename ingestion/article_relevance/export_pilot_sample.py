"""Export a deterministic, pair-diverse sample from the published DuckDB warehouse."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

import duckdb


DEFAULT_DATABASE = Path("/data/warehouse/diplomap.duckdb")
DEFAULT_OUTPUT = Path("/tmp/article_relevance_pilot_sample.csv")
SAMPLE_QUERY = Path(__file__).with_name("pilot_sample.sql")
SAMPLE_SIZE = 100


def export_sample(database_path: Path, output_path: Path) -> int:
    if not database_path.is_file():
        raise FileNotFoundError(f"DuckDB warehouse does not exist: {database_path}")

    with duckdb.connect(str(database_path), read_only=True) as connection:
        rows = connection.execute(SAMPLE_QUERY.read_text(encoding="utf-8")).fetchall()
        columns = [description[0] for description in connection.description]

    if len(rows) < SAMPLE_SIZE:
        raise RuntimeError(
            f"Expected {SAMPLE_SIZE} eligible article/country-pair rows, found {len(rows)}. "
            "Check that stg_gdelt_event is current and contains enough NumSources = 1 rows."
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as output_file:
        writer = csv.writer(output_file)
        writer.writerow(columns)
        writer.writerows(rows)

    return len(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    row_count = export_sample(args.database, args.output)
    print(f"Exported {row_count} rows to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
