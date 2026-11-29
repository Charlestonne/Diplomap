"""Test of examples.sql (BQ1 to BQ5 and the build of kpi_visit_day) on the sample warehouse.

Run from the repository root:

    pytest warehouse/tests/test_examples_sql.py

Requires: duckdb, pytest.

The sample warehouse is rebuilt from schema.sql and sample_datasets/ (warehouse/sample_warehouse.py), then the serving
views are created. Every business query must return rows, and kpi_visit_day must agree with v_kpi_visit.
"""

import re
import sys
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from warehouse.sample_warehouse import load_sample
from warehouse.views.build_views import build_views

EXAMPLES = ROOT / "examples.sql"


@pytest.fixture(scope="module")
def connection():
    connection = duckdb.connect()
    load_sample(connection)
    build_views(connection)
    return connection


def statements() -> dict[str, str]:
    """The statements of examples.sql by name: BUILD, BQ1 to BQ5b and KPI, as written in their first comment."""
    found = {}
    for statement in EXAMPLES.read_text().split(";"):
        name = re.search(r"^-- (BUILD|BQ\d+b?|KPI)\b", statement, flags=re.MULTILINE)
        if name:
            found[name.group(1)] = statement
    return found


def test_examples_file_holds_every_statement():
    assert list(statements()) == ["BUILD", "BQ1", "BQ2", "BQ3", "BQ4", "BQ5", "BQ5b", "KPI"]


@pytest.fixture(scope="module")
def built(connection):
    connection.execute(statements()["BUILD"])
    return connection


def run(connection, name, **parameters):
    return connection.execute(statements()[name], parameters or None).fetchall()


def test_kpi_visit_day_has_thirty_rows_per_visit(built):
    visits = built.execute("SELECT count(*) FROM fact_visit").fetchone()[0]
    assert visits > 0
    assert built.execute("SELECT count(*) FROM kpi_visit_day").fetchone()[0] == 30 * visits
    assert built.execute(
        "SELECT count(*) FROM kpi_visit_day WHERE window_period = 'PRE' AND day_offset NOT BETWEEN -15 AND -1"
    ).fetchone()[0] == 0
    assert built.execute(
        "SELECT count(*) FROM kpi_visit_day WHERE window_period = 'POST' AND day_offset NOT BETWEEN 1 AND 15"
    ).fetchone()[0] == 0


def test_kpi_visit_day_counts_the_events_of_v_visit_event(built):
    assert built.execute("SELECT sum(n_events) FROM kpi_visit_day").fetchone()[0] == built.execute(
        "SELECT count(*) FROM v_visit_event").fetchone()[0]


@pytest.mark.parametrize("name", ["BQ1", "BQ2", "BQ3", "BQ5", "BQ5b"])
def test_business_query_returns_rows(built, name):
    assert run(built, name)


def test_bq4_returns_the_events_of_a_visit(built):
    visit_key = built.execute(
        "SELECT visit_key FROM v_visit_event GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1").fetchone()[0]
    rows = run(built, "BQ4", visit_key=visit_key)
    assert rows
    assert {row[0] for row in rows} == {"PRE", "POST"}


def test_kpi_query_gives_the_figures_of_v_kpi_visit(built):
    rows = run(built, "KPI")
    expected = built.execute(
        "SELECT visit_key, n_events_pre, n_events_post, delta_tone, delta_goldstein, delta_coop_share, is_low_volume "
        "FROM v_kpi_visit ORDER BY visit_key").fetchall()
    assert rows
    assert [r[0] for r in rows] == [e[0] for e in expected]
    for row, want in zip(rows, expected):
        assert row[1:3] == want[1:3]
        assert row[6] == want[6]
        for got, wanted in zip(row[3:6], want[3:6]):
            assert got == pytest.approx(wanted) if wanted is not None else got is None
