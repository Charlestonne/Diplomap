"""Tests for the GDELT fact candidates (warehouse/dimensions_and_facts/fact_gdelt.sql) and their quality rules.

Run from the repository root:

    pytest warehouse/tests/test_fact_gdelt.py

Requires: duckdb, psutil, pytest.

Two events go through the real event and mention staging: event 1 is mentioned by three articles of two outlets,
event 2 by none. media_count counts outlets, and the gate quarantines an event without any mention and a mention
outside the 30-day window.
"""

from pathlib import Path

import duckdb

from warehouse.quality_gate import quarantine as gate
from warehouse.staging import load_gdelt_mention_raw as mention_loader
from warehouse.staging import load_gdelt_raw as event_loader

WAREHOUSE = Path(__file__).resolve().parents[1]

EVENT = dict(
    GlobalEventID=1, Day=20250110, DATEADDED=20250110120000, Actor1CountryCode="FRA", Actor2CountryCode="DEU",
    EventCode="042", EventRootCode="04", QuadClass=1, GoldsteinScale=1.9, AvgTone=-1.5, NumMentions=1,
    SOURCEURL="http://a", source_file="e.zip",
)
EVENTS = [EVENT, {**EVENT, "GlobalEventID": 2, "SOURCEURL": "http://b"}]

MENTION = dict(
    GlobalEventID=1, MentionTimeDate=20250110120000, MentionSourceName="lemonde.fr",
    MentionIdentifier="https://lemonde.fr/a", SentenceID=1, Confidence=30, source_file="m.zip",
)
MENTIONS = [
    MENTION,
    {**MENTION, "SentenceID": 2, "Confidence": 90},  # same article, a clearer sentence
    {**MENTION, "MentionIdentifier": "https://lemonde.fr/b", "MentionTimeDate": 20250111080000},  # same outlet
    {**MENTION, "MentionSourceName": "bbc.co.uk", "MentionIdentifier": "https://bbc.co.uk/c"},
]

DIMENSIONS = """
CREATE TABLE dim_date AS SELECT DATE '2025-01-10' AS date_key;
CREATE TABLE dim_country AS SELECT * FROM (VALUES (1, 'FRA'), (2, 'DEU')) AS t(country_key, cameo_code);
CREATE TABLE dim_event_type AS SELECT 1 AS event_type_key, '042' AS cameo_code;
-- Empty LLM relevance cache: no article is discarded, so every event reaches the fact candidates.
CREATE TABLE event_relevance (gdelt_event_id BIGINT, decision VARCHAR);
"""


def insert(connection, table, rows):
    columns = list(rows[0])
    connection.executemany(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
        [[row[c] for c in columns] for row in rows],
    )


def build():
    connection = duckdb.connect()
    event_loader.create_schema(connection)
    mention_loader.create_schema(connection)
    insert(connection, "stg_gdelt_raw", EVENTS)
    insert(connection, "stg_gdelt_mention_raw", MENTIONS)
    connection.execute((WAREHOUSE / "staging" / "build_stg_gdelt_event.sql").read_text())
    connection.execute((WAREHOUSE / "staging" / "build_stg_gdelt_mention.sql").read_text())
    connection.execute(DIMENSIONS)
    return connection


def test_media_count_counts_outlets():
    connection = build()
    connection.execute((WAREHOUSE / "dimensions_and_facts" / "fact_gdelt.sql").read_text())

    rows = connection.execute(
        "SELECT gdelt_event_id, num_mentions, media_count FROM stg_fact_gdelt ORDER BY 1"
    ).fetchall()
    assert rows == [(1, 1, 2), (2, 1, None)]


def test_mention_keeps_one_row_per_article_with_its_highest_confidence():
    connection = build()

    rows = connection.execute(
        "SELECT mention_url, confidence FROM stg_gdelt_mention ORDER BY mention_url"
    ).fetchall()
    assert rows == [("https://bbc.co.uk/c", 30), ("https://lemonde.fr/a", 90), ("https://lemonde.fr/b", 30)]


def test_gate_quarantines_unmentioned_events_and_out_of_window_mentions():
    connection = build()
    # Built rows are already inside the window: break one by hand, as a rerun on bad data would.
    connection.execute(
        "INSERT INTO stg_gdelt_mention SELECT * REPLACE (-1 AS days_after_event, 'https://x' AS mention_url) "
        "FROM stg_gdelt_mention LIMIT 1"
    )
    gate.run(connection, ["stg_gdelt_mention"])
    connection.execute((WAREHOUSE / "dimensions_and_facts" / "fact_gdelt.sql").read_text())

    gate.run(connection, ["stg_fact_gdelt"])

    assert connection.execute("SELECT gdelt_event_id FROM stg_fact_gdelt").fetchall() == [(1,)]
    assert connection.execute("SELECT count(*) FROM stg_gdelt_mention WHERE days_after_event < 0").fetchone()[0] == 0
    quarantined = connection.execute(
        "SELECT rule_id, row_data->>'gdelt_event_id' FROM quality_quarantine ORDER BY 1"
    ).fetchall()
    assert quarantined == [
        ("gdelt_13_mention_outside_window", "1"),
        ("gdelt_14_media_count_missing", "2"),
    ]


def test_a_removed_rule_copied_from_an_older_warehouse_is_deleted():
    """quality_rule is copied from the published warehouse: a removed rule must not survive the copy."""
    connection = build()
    connection.execute((WAREHOUSE / "quality_gate" / "checks.sql").read_text())
    connection.execute(
        "INSERT INTO quality_rule VALUES ('gdelt_15_weight_invalid', 'stg_fact_gdelt', 'P2', 'old', 'weight <= 0')"
    )
    connection.execute((WAREHOUSE / "dimensions_and_facts" / "fact_gdelt.sql").read_text())

    results = gate.run(connection, ["stg_fact_gdelt"])

    assert "gdelt_15_weight_invalid" not in {result["rule_id"] for result in results}
