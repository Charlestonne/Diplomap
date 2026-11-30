"""Load the fact tables: build the candidate rows, run the quality gate on them, insert the valid ones.

    python warehouse/dimensions_and_facts/build_facts.py --database data/warehouse/warehouse_build.duckdb

Needs schema.sql, the dimensions, stg_visit (P3) and stg_gdelt_event (P2) in the database. The SQL is the one of
the dbt models stg_fact_visit and fact_visit (dbt/models/gold), the same that dbt runs in production.
Writes to the build file only; warehouse/publish.py (P1-11) publishes it as diplomap.duckdb.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import duckdb

from warehouse.dbt_build import dbt_variables, render_model
from warehouse.quality_gate import quarantine as gate


def build_fact_visit(connection: duckdb.DuckDBPyConnection) -> int:
    """Rebuild fact_visit from stg_visit and return its row count."""
    connection.execute(f"CREATE OR REPLACE TABLE stg_fact_visit AS {render_model('stg_fact_visit', dbt_variables())}")
    return load_fact_visit(connection)


def load_fact_visit(connection: duckdb.DuckDBPyConnection) -> int:
    """Run the visit_* quality rules on stg_fact_visit, then replace fact_visit with the valid rows."""
    gate.run(connection, ["stg_fact_visit"])
    connection.execute("DELETE FROM fact_visit")
    connection.execute(f"INSERT INTO fact_visit {render_model('fact_visit')}")
    return connection.execute("SELECT count(*) FROM fact_visit").fetchone()[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", type=Path, default=Path("data/warehouse/warehouse_build.duckdb"))
    args = parser.parse_args()
    with duckdb.connect(str(args.database)) as connection:
        print(f"fact_visit: {build_fact_visit(connection)} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
