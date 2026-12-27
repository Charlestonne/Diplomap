"""Minimal sample warehouse, rebuilt from schema.sql and sample_datasets/ in any DuckDB connection.

    from warehouse.sample_warehouse import load_sample
    counts = load_sample(connection)

It never reads or writes data/sample. Steps: schema.sql, a few dimension rows, the candidate visits of
sample_datasets/fact_visit.csv through the quality gate (build_facts.load_fact_visit), then a deterministic
set of GDELT events for the visitor-host pairs of the valid visits, one per pair and day in the PRE and POST windows.
The dimension rows and the events are hand-made here: P3 and P2 have not published samples of them (see
sample_datasets/README.md).
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from warehouse.dimensions_and_facts.build_facts import load_fact_visit

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_SQL = ROOT / "warehouse" / "dimensions_and_facts" / "schema.sql"
SAMPLE_CSV = ROOT / "sample_datasets" / "fact_visit.csv"

DIMENSIONS = """
INSERT INTO dim_country (country_key, country_name, iso3_code, fips_code, cameo_code, region) VALUES
    (1, 'France', 'FRA', 'FR', 'FRA', NULL), (2, 'Germany', 'DEU', 'GM', 'DEU', NULL),
    (3, 'Japan', 'JPN', 'JA', 'JPN', NULL), (4, 'United States', 'USA', 'US', 'USA', NULL),
    (5, 'Brazil', 'BRA', 'BR', 'BRA', NULL), (6, 'India', 'IND', 'IN', 'IND', NULL),
    (7, 'China', 'CHN', 'CH', 'CHN', NULL), (8, 'Italy', 'ITA', 'IT', 'ITA', NULL);
INSERT INTO dim_leader VALUES
    (1, 'Q100001', 'Sample Leader A', 'President', 1, DATE '2022-05-14', NULL),
    (2, 'Q100002', 'Sample Leader B', 'Chancellor', 2, DATE '2021-12-08', NULL),
    (3, 'Q100003', 'Sample Leader C', 'Prime Minister', 3, DATE '2024-10-01', NULL),
    (4, 'Q100004', 'Sample Leader D', 'President', 4, DATE '2025-01-20', NULL);
INSERT INTO dim_event_type (
    event_type_key, cameo_code, event_description, root_code, quad_class, is_cooperative
) VALUES
    (1, '042', 'Make a visit', '04', 1, TRUE),
    (2, '190', 'Use conventional military force, not specified below', '19', 4, FALSE);
INSERT INTO dim_date
SELECT CAST(d AS DATE), year(d), month(d), week(d), day(d)
FROM generate_series(DATE '2024-12-17', DATE '2025-07-15', INTERVAL 1 DAY) AS t(d);
"""

# One event per (pair, day) of every PRE and POST window; the pair is stored in the visit direction.
# Every third event is a conflict, so the PRE and POST means differ from visit to visit.
EVENTS = """
INSERT INTO fact_gdelt_event
WITH days AS (
    SELECT DISTINCT visitor_country_key AS a1, host_country_key AS a2, CAST(g.d AS DATE) AS event_date
    FROM fact_visit v, generate_series(v.pre_window_start, v.pre_window_end, INTERVAL 1 DAY) AS g(d)
    UNION
    SELECT DISTINCT visitor_country_key, host_country_key, CAST(g.d AS DATE)
    FROM fact_visit v, generate_series(v.post_window_start, v.post_window_end, INTERVAL 1 DAY) AS g(d)
), numbered AS (
    SELECT row_number() OVER (ORDER BY event_date, a1, a2) AS id, * FROM days
)
SELECT id, event_date, a1, a2,
       CASE WHEN id % 3 = 0 THEN 2 ELSE 1 END,
       'https://example.org/event/' || id,
       CASE WHEN id % 3 = 0 THEN -5.0 ELSE 3.0 END,
       -1.0 - (id % 4),
       1 + (id % 5),
       1 + (id % 5),
       sqrt(1 + (id % 5))
FROM numbered;
"""


def load_sample(connection: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Fill an empty connection with the sample warehouse and return the row count of each table."""
    connection.execute(SCHEMA_SQL.read_text())
    connection.execute(DIMENSIONS)
    connection.execute(
        f"""
        CREATE TABLE stg_fact_visit AS
        SELECT * FROM read_csv('{SAMPLE_CSV.as_posix()}', header = true, columns = {{
            'leader_id': 'VARCHAR', 'host_country_iso3': 'VARCHAR', 'leader_key': 'INTEGER',
            'visitor_country_key': 'INTEGER', 'host_country_key': 'INTEGER',
            'start_date_key': 'DATE', 'end_date_key': 'DATE', 'duration_days': 'INTEGER',
            'is_multilateral': 'BOOLEAN', 'is_transit': 'BOOLEAN', 'matched_in_gdelt': 'BOOLEAN',
            'wiki_page_id': 'BIGINT', 'wiki_revision_id': 'BIGINT', 'pre_window_start': 'DATE',
            'pre_window_end': 'DATE', 'post_window_start': 'DATE', 'post_window_end': 'DATE'}})
        """
    )
    load_fact_visit(connection)
    connection.execute(EVENTS)
    return table_counts(connection)


def table_counts(connection: duckdb.DuckDBPyConnection) -> dict[str, int]:
    tables = ("dim_country", "dim_date", "dim_event_type", "dim_leader", "fact_visit", "fact_gdelt_event",
              "quality_quarantine")
    return {t: connection.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
