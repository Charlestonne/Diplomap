"""Tests for stg_gdelt_mention (warehouse/staging/build_stg_gdelt_mention.sql).

Run from the repository root:

    pytest warehouse/tests/test_staging_gdelt_mention.py

Requires: duckdb, psutil, pytest.

Two events go through the real event rules: event 1 is kept, event 2 is dropped by R1 (same country on both sides).
Then one mention per case, each kept or dropped for one reason only.
"""

from pathlib import Path

import duckdb

from warehouse.staging import load_gdelt_mention_raw as mention_loader
from warehouse.staging import load_gdelt_raw as event_loader

STAGING = Path(__file__).resolve().parents[1] / "staging"
EVENT_SQL = STAGING / "build_stg_gdelt_event.sql"
MENTION_SQL = STAGING / "build_stg_gdelt_mention.sql"

# Only the columns the event rules read; the others stay NULL.
EVENT = dict(
    GlobalEventID=1, Day=20250110, DATEADDED=20250110120000,
    Actor1CountryCode="FRA", Actor2CountryCode="DEU", EventCode="042", SOURCEURL="http://a", source_file="e.zip",
)
EVENTS = [EVENT, {**EVENT, "GlobalEventID": 2, "Actor2CountryCode": "FRA"}]

MENTION = dict(
    GlobalEventID=1, EventTimeDate=20250110120000, MentionTimeDate=20250110120000, MentionType=1,
    MentionSourceName="lemonde.fr", MentionIdentifier="https://lemonde.fr/a", SentenceID=1, Confidence=100,
    source_file="m.zip",
)
MENTIONS = [
    MENTION,                                                                                 # kept: day of the event
    {**MENTION, "MentionTimeDate": 20250110121500, "SentenceID": 4},                         # same article, later sentence: merged
    {**MENTION, "MentionSourceName": "bbc.co.uk", "MentionIdentifier": "https://bbc.co.uk/b",
     "MentionTimeDate": 20250209235959},                                                     # kept: 30 days after (bound)
    {**MENTION, "MentionSourceName": "elpais.com", "MentionIdentifier": "https://elpais.com/c",
     "MentionTimeDate": 20250210000000},                                                     # dropped: 31 days after
    {**MENTION, "MentionSourceName": "faz.net", "MentionIdentifier": "https://faz.net/d",
     "MentionTimeDate": 20250109235959},                                                     # dropped: before the event day
    {**MENTION, "GlobalEventID": 2},                                                         # dropped: event rejected by R1
    {**MENTION, "GlobalEventID": 3},                                                         # dropped: event not loaded
]


def build(events, mentions):
    connection = duckdb.connect()
    event_loader.create_schema(connection)
    mention_loader.create_schema(connection)
    for table, rows in (("stg_gdelt_raw", events), ("stg_gdelt_mention_raw", mentions)):
        columns = list(rows[0])
        connection.executemany(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
            [[row[c] for c in columns] for row in rows],
        )
    connection.execute(EVENT_SQL.read_text())
    connection.execute(MENTION_SQL.read_text())
    return connection


def test_keeps_one_row_per_article_of_kept_events_within_30_days():
    connection = build(EVENTS, MENTIONS)

    rows = connection.execute(
        """
        SELECT gdelt_event_id, source_name, mention_url, strftime(mention_time, '%Y%m%d%H%M%S'), days_after_event
        FROM stg_gdelt_mention
        ORDER BY mention_time
        """
    ).fetchall()
    assert rows == [
        (1, "lemonde.fr", "https://lemonde.fr/a", "20250110120000", 0),
        (1, "bbc.co.uk", "https://bbc.co.uk/b", "20250209235959", 30),
    ]


def test_merged_duplicate_keeps_the_first_seen():
    later_first = [{**MENTION, "MentionTimeDate": 20250110121500, "SentenceID": 4}, MENTION]
    connection = build(EVENTS, later_first)

    rows = connection.execute(
        "SELECT strftime(mention_time, '%Y%m%d%H%M%S') FROM stg_gdelt_mention"
    ).fetchall()
    assert rows == [("20250110120000",)]
