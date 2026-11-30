"""Run the dbt project (dbt/) on a DuckDB build file, with the GDELT quality gate between two phases.

    python -m warehouse.dbt_build --database data/warehouse/warehouse_build.duckdb

Phase 1 builds the dimensions and the candidate facts stg_fact_gdelt and stg_fact_visit (unresolved keys left NULL).
The quality gate then moves the invalid candidates to quality_quarantine (rules gdelt_10..12 and visit_01..07).
Phase 2 builds everything else (fact_gdelt_event and fact_visit from the cleaned candidates, serving views) with its
tests. The dbt executable is $DBT_EXECUTABLE, or `dbt` on the PATH.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

import duckdb

from warehouse.production_loader import DEFAULT_ANALYSIS_CONFIG, production_summary, read_analysis_config
from warehouse.quality_gate import quarantine

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "dbt"
CAMEO_EVENTCODES_FILE = ROOT / "DB/CAMEO.eventcodes.txt"
# Candidate fact tables checked by the quality gate between the two dbt phases.
CANDIDATES = ("stg_fact_gdelt", "stg_fact_visit")
CANDIDATES_WITH_PARENTS = tuple(f"+{name}" for name in CANDIDATES)
CANDIDATE_CHILDREN = tuple(f"{name}+" for name in CANDIDATES)


def dbt_variables(analysis_config=DEFAULT_ANALYSIS_CONFIG) -> dict:
    analysis = read_analysis_config(analysis_config)
    return {
        "analysis_start_date": analysis["start_date"],
        "analysis_end_date": analysis["end_date"],
        "analysis_window_days": analysis["window_days"],
        "cameo_eventcodes_file": str(CAMEO_EVENTCODES_FILE),
    }


def run_dbt(database, variables: dict, *selection: str) -> None:
    subprocess.run(
        [
            os.environ.get("DBT_EXECUTABLE", "dbt"), "build",
            "--project-dir", str(PROJECT),
            "--profiles-dir", str(PROJECT),
            "--target", "warehouse",
            "--target-path", "/tmp/diplomap-dbt-target",
            "--log-path", "/tmp/diplomap-dbt-logs",
            "--vars", json.dumps(variables),
            *selection,
        ],
        check=True,
        env={**os.environ, "DBT_DUCKDB_PATH": str(database)},
    )


def build(database, analysis_config=DEFAULT_ANALYSIS_CONFIG) -> dict:
    """Build the production tables and views in `database`; return their row counts."""
    variables = dbt_variables(analysis_config)
    # cautious: only the tests whose parents are all built here; the relationship tests from the facts to these
    # dimensions run in phase 2.
    run_dbt(database, variables, "--select", *CANDIDATES_WITH_PARENTS, "--indirect-selection", "cautious")
    with duckdb.connect(str(database)) as connection:
        results = quarantine.run(connection, list(CANDIDATES))
    if {result["table_name"] for result in results} != set(CANDIDATES) or any(
        result["status"] == "table_missing" for result in results
    ):
        raise RuntimeError(f"Fact quality gate did not run on {CANDIDATES}: {results}")
    # Selected positively (not --exclude +candidate) so the relationship tests towards the phase-1 dimensions still
    # run; the candidates themselves are excluded so the quarantined rows are not rebuilt.
    run_dbt(database, variables, "--select", *CANDIDATE_CHILDREN, "--exclude", *CANDIDATES)
    with duckdb.connect(str(database), read_only=True) as connection:
        return production_summary(connection)


def render_model(name: str, variables: dict | None = None) -> str:
    """SQL of the dbt model `name` as plain DuckDB SQL, so Python callers and tests run the same SQL as dbt.

    ponytail: only the config/ref/source/var tags our models use; any other Jinja raises. Use dbt compile if the
    models need macros or control flow.
    """
    path = next(PROJECT.glob(f"models/**/{name}.sql"))
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", path.read_text(encoding="utf-8"), flags=re.S)
    sql = re.sub(r"\{\{\s*ref\(\s*'(\w+)'\s*\)\s*\}\}", r"\1", sql)
    sql = re.sub(r"\{\{\s*source\(\s*'\w+'\s*,\s*'(\w+)'\s*\)\s*\}\}", r"\1", sql)
    sql = re.sub(r"\{\{\s*var\(\s*['\"](\w+)['\"]\s*\)\s*\}\}", lambda match: str((variables or {})[match[1]]), sql)
    if "{{" in sql or "{%" in sql:
        raise ValueError(f"dbt model {name} uses Jinja that render_model does not support")
    return sql


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", type=Path, default=Path("data/warehouse/warehouse_build.duckdb"))
    parser.add_argument("--analysis-config", type=Path, default=DEFAULT_ANALYSIS_CONFIG)
    args = parser.parse_args()
    print(json.dumps(build(args.database, args.analysis_config), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
