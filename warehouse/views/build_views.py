"""Create the serving views on top of fact_visit and fact_gdelt_event, in the build file
(warehouse/publish.py publishes it as diplomap.duckdb).

    python warehouse/views/build_views.py --database data/warehouse/warehouse_build.duckdb

The SQL is the one of the dbt models (dbt/models/serving), rendered by warehouse.dbt_build.render_model, so the
sample pipeline and the tests run exactly the views that dbt builds in production.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import duckdb

from warehouse.dbt_build import render_model

VIEWS = ["v_visit", "v_visit_event", "v_kpi_visit"]   # dependency order


def build_views(connection: duckdb.DuckDBPyConnection) -> None:
    """Create or replace every serving view."""
    for view in VIEWS:
        connection.execute(f"CREATE OR REPLACE VIEW {view} AS\n{render_model(view)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", type=Path, default=Path("data/warehouse/warehouse_build.duckdb"))
    args = parser.parse_args()
    with duckdb.connect(str(args.database)) as connection:
        build_views(connection)
    print(f"views: {', '.join(VIEWS)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
