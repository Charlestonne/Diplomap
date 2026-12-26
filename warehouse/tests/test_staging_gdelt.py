"""Tests for the GDELT staging rules (warehouse/staging/build_stg_gdelt_event.sql).

Run from the repository root:

    pytest warehouse/tests/test_staging_gdelt.py

Requires: duckdb, psutil, pytest.

One kept event, then one event per rule that must be dropped for that reason only.
"""

import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "warehouse" / "staging"))
import load_gdelt_raw as loader  # noqa: E402

GDELT_SQL = ROOT / "warehouse" / "staging" / "build_stg_gdelt_event.sql"

KEPT = dict(
    GlobalEventID=1, Day=20250110, DATEADDED=20250110120000,
    Actor1CountryCode="FRA", Actor2CountryCode="DEU", EventCode="042", EventRootCode="04",
    QuadClass=1, GoldsteinScale=1.9, AvgTone=-1.5, NumMentions=4, IsRootEvent=1,
    SOURCEURL="http://a", source_file="f.zip",
    # Actor identity and type fields: used by R6 where applicable and retained for audit.
    Actor1Code="FRAGOV", Actor1Name="FRANCE", Actor1Type1Code="GOV", Actor1Type2Code=None, Actor1Type3Code=None,
    Actor2Code="DEU", Actor2Name="GERMANY", Actor2Type1Code="MIL", Actor2Type2Code=None, Actor2Type3Code=None,
    EventBaseCode="042", NumSources=1, NumArticles=3, ActionGeo_Type=1, ActionGeo_CountryCode="GM",
)
CASES = {
    2: dict(Actor2CountryCode=None),                       # R1 missing country
    3: dict(Actor2CountryCode="EUR"),                      # R1 region code
    4: dict(Actor2CountryCode="FRA"),                      # R1 same country
    5: dict(Day=20241216, DATEADDED=20241216120000),       # R2 before the period
    6: dict(Day=20250716, DATEADDED=20250716120000),       # R2 after the period
    7: dict(DATEADDED=20250210120000),                     # R2 reported 31 days late
    8: dict(NumMentions=1),                                # R3 single mention
    9: dict(DATEADDED=20250110121500),                     # R4 same action, pair, article, reported later
    10: dict(Actor1CountryCode="DEU", Actor2CountryCode="FRA"),  # kept: other direction
    11: dict(SOURCEURL="http://b"),                        # kept: other article
    12: dict(DATEADDED=20250209120000, SOURCEURL="http://c"),  # kept: exactly 30 days late (R2 boundary)
    13: dict(Actor2Type1Code="REB", SOURCEURL="http://d"),  # R5 armed group on one side
    14: dict(Actor1Type2Code="MNC", SOURCEURL="http://e"),  # R5 state type first, company second
    15: dict(Actor2Type3Code="MED", SOURCEURL="http://f"),  # R5 non-state type in third position
    # R5 before R4: same action, pair and article as event 1 and reported earlier, but non-state. Dropped by R5,
    # so it cannot make event 1 a copy.
    16: dict(DATEADDED=20250110110000, Actor1Type1Code="REB"),
    17: dict(Actor1Type1Code=None, SOURCEURL="http://g"),  # R6 actor 1 has no explicit state type
    18: dict(Actor2Type1Code=None, SOURCEURL="http://h"),  # R6 actor 2 has no explicit state type
    19: dict(Actor1Type1Code=None, Actor1Type2Code="LEG", SOURCEURL="http://i"),  # R6 checks secondary type
    20: dict(Actor2Type1Code=None, Actor2Type2Code=None, Actor2Type3Code="JUD",
             SOURCEURL="http://j"),  # R6 checks tertiary type
}


def build(rows):
    connection = duckdb.connect()
    loader.create_schema(connection)
    columns = list(KEPT)
    connection.executemany(
        f"INSERT INTO stg_gdelt_raw ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
        [[row[c] for c in columns] for row in rows],
    )
    connection.execute(GDELT_SQL.read_text())
    return connection


def test_rules_keep_and_drop_the_right_events():
    rows = [KEPT] + [{**KEPT, "GlobalEventID": event_id, **change} for event_id, change in CASES.items()]
    connection = build(rows)

    kept = [r[0] for r in connection.execute(
        "SELECT gdelt_event_id FROM stg_gdelt_event ORDER BY 1").fetchall()]
    assert kept == [1, 10, 11, 12, 19, 20]


def test_context_columns_are_carried_through():
    connection = build([KEPT])

    row = connection.execute(
        """
        SELECT actor1_code, actor1_name, actor1_type1_code, actor1_type2_code, actor1_type3_code,
               actor2_code, actor2_name, actor2_type1_code, actor2_type2_code, actor2_type3_code,
               event_base_code, num_sources, num_articles, action_geo_type, action_geo_country_code
        FROM stg_gdelt_event
        """
    ).fetchall()
    assert row == [("FRAGOV", "FRANCE", "GOV", None, None, "DEU", "GERMANY", "MIL", None, None,
                    "042", 1, 3, 1, "GM")]
