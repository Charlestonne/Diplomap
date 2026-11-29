"""Reduced chain of the warehouse pipeline, run on the sample: build, views, graph sync, atomic publication last.

    python -m warehouse.pipeline_steps [--data-dir DIR] [--no-graph]

Writes only the build file DIR/warehouse/warehouse_build.duckdb, never the published file in place (a stale build
file is deleted first). The graph sync (Neo4j, NEO4J_* variables) reads the build file, as documented in
warehouse/diplomatic_graph/sync.py, so the graph matches the warehouse about to be published. The build file is then
published as DIR/warehouse/diplomap.duckdb with warehouse/publish.py, as the last step. Without --data-dir a
temporary directory is used. The command asserts the row counts of the sample and exits 1 on any mismatch.

Steps, standalone functions:
    build_sample   load_sample(connection) then build_views(connection), on the build file; the connection is closed
    sync_graph     Neo4j projection of the build file (read-only)
    publish        publish_warehouse(build, final)
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

import duckdb

from warehouse.publish import prepare_build_path, publish_warehouse
from warehouse.sample_warehouse import load_sample
from warehouse.views.build_views import build_views

# Rows of the sample warehouse (warehouse/sample_warehouse.py): 31 candidate visits, 6 quarantined by the gate.
EXPECTED_COUNTS = {
    "dim_country": 8,
    "dim_leader": 4,
    "fact_visit": 25,
    "quality_quarantine": 6,
}


def build_path(data_dir: Path) -> Path:
    return data_dir / "warehouse" / "warehouse_build.duckdb"


def final_path(data_dir: Path) -> Path:
    return data_dir / "warehouse" / "diplomap.duckdb"


def build_sample(data_dir: Path) -> dict[str, int]:
    """Rebuild the build file from scratch: sample warehouse and serving views. Return the table counts."""
    build = prepare_build_path(build_path(data_dir), final_path=final_path(data_dir))
    build.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(build)) as connection:
        counts = load_sample(connection)
        build_views(connection)
    return counts


def publish(data_dir: Path) -> Path:
    return publish_warehouse(build_path(data_dir), final_path(data_dir))


def sync_graph(data_dir: Path) -> dict[str, int]:
    from neo4j import GraphDatabase

    from warehouse.diplomatic_graph.sync import sync

    auth = (os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"])
    with duckdb.connect(str(build_path(data_dir)), read_only=True) as connection, \
            GraphDatabase.driver(os.environ.get("NEO4J_URI", "bolt://localhost:7687"), auth=auth) as driver:
        return sync(connection, driver)


def assert_published(data_dir: Path) -> dict[str, int]:
    """Check the published file: expected table counts, views as large as their source, build file gone."""
    assert final_path(data_dir).is_file(), "published warehouse is missing"
    assert not build_path(data_dir).exists(), "build file still exists after publication"
    with duckdb.connect(str(final_path(data_dir)), read_only=True) as connection:
        counts = {t: connection.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in EXPECTED_COUNTS}
        views = {v: connection.execute(f"SELECT count(*) FROM {v}").fetchone()[0]
                 for v in ("v_visit", "v_kpi_visit", "v_visit_event")}
        events = connection.execute("SELECT count(*) FROM fact_gdelt_event").fetchone()[0]
    assert counts == EXPECTED_COUNTS, f"row counts {counts}, expected {EXPECTED_COUNTS}"
    assert views["v_visit"] == views["v_kpi_visit"] == counts["fact_visit"], f"view counts {views}"
    assert events > 0 and views["v_visit_event"] > 0, "no GDELT event, or none attributed to a visit"
    return {**counts, **views, "fact_gdelt_event": events}


def run(data_dir: Path, graph: bool = True) -> dict:
    build_sample(data_dir)
    result = {}
    if graph:
        synced = sync_graph(data_dir)
        assert synced["leaders"] == EXPECTED_COUNTS["dim_leader"], f"graph counts {synced}"
        assert synced["countries"] == EXPECTED_COUNTS["dim_country"], f"graph counts {synced}"
        result["graph"] = synced
    publish(data_dir)
    result["published"] = assert_published(data_dir)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, help="default: a new temporary directory")
    parser.add_argument("--no-graph", action="store_true", help="skip the Neo4j sync")
    args = parser.parse_args()
    data_dir = args.data_dir or Path(tempfile.mkdtemp(prefix="diplomap_pipeline_"))
    try:
        result = run(data_dir, graph=not args.no_graph)
    except AssertionError as error:
        print(f"FAILED: {error}", file=sys.stderr)
        return 1
    print(f"OK in {data_dir}: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
