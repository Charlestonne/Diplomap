"""Tests for the reduced pipeline chain (warehouse/pipeline_steps.py).

Run from the repository root:

    pytest warehouse/tests/test_pipeline_steps.py

Requires: duckdb, pytest. The Neo4j sync is not run here (it is covered by test_diplomatic_graph.py, which needs a
running Neo4j): the chain is run with graph=False.
"""

import sys
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from warehouse import pipeline_steps as steps


def test_chain_publishes_the_sample_and_asserts_its_row_counts(tmp_path):
    result = steps.run(tmp_path, graph=False)

    assert result["published"]["fact_visit"] == 25
    assert steps.final_path(tmp_path).is_file()
    assert not steps.build_path(tmp_path).exists()


def test_rerun_replaces_the_published_file_and_never_writes_it_in_place(tmp_path):
    steps.run(tmp_path, graph=False)
    published = steps.final_path(tmp_path)
    first_inode = published.stat().st_ino
    with duckdb.connect(str(published), read_only=True) as connection:
        before = connection.execute("SELECT * FROM v_kpi_visit ORDER BY visit_key").fetchall()

    steps.run(tmp_path, graph=False)

    assert published.stat().st_ino != first_inode  # a new file was swapped in, not the old one rewritten
    with duckdb.connect(str(published), read_only=True) as connection:
        assert connection.execute("SELECT * FROM v_kpi_visit ORDER BY visit_key").fetchall() == before


def test_chain_order_is_build_then_sync_on_the_build_file_then_publish(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(steps, "build_sample", lambda d: calls.append("build") or {})
    monkeypatch.setattr(steps, "sync_graph", lambda d: calls.append("sync") or {"leaders": 4, "countries": 8})
    monkeypatch.setattr(steps, "publish", lambda d: calls.append("publish"))
    monkeypatch.setattr(steps, "assert_published", lambda d: calls.append("assert") or {})

    steps.run(tmp_path, graph=True)

    assert calls == ["build", "sync", "publish", "assert"]


def test_a_stale_build_file_is_deleted_before_the_build(tmp_path):
    build = steps.build_path(tmp_path)
    build.parent.mkdir(parents=True)
    with duckdb.connect(str(build)) as connection:
        connection.execute("CREATE TABLE leftover (x INTEGER)")

    steps.build_sample(tmp_path)

    with duckdb.connect(str(build), read_only=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'leftover'").fetchone()[0] == 0


def test_assert_published_fails_on_a_wrong_row_count(tmp_path):
    steps.run(tmp_path, graph=False)
    with duckdb.connect(str(steps.final_path(tmp_path))) as connection:
        connection.execute("DELETE FROM quality_quarantine WHERE rule_id = 'visit_01_leader_unknown'")
    with pytest.raises(AssertionError, match="row counts"):
        steps.assert_published(tmp_path)


def test_command_line_runs_the_chain_without_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["pipeline_steps", "--data-dir", str(tmp_path), "--no-graph"])
    assert steps.main() == 0
