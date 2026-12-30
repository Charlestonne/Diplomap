from __future__ import annotations

from pathlib import Path

import duckdb


ROOT = Path(__file__).resolve().parents[2]
FACT_SQL = ROOT / "warehouse" / "dimensions_and_facts" / "fact_gdelt.sql"


def test_fact_filter_discards_only_events_decided_discard() -> None:
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            """
            CREATE TABLE stg_gdelt_event (
                gdelt_event_id BIGINT,
                event_date DATE,
                actor1_country_code VARCHAR,
                actor2_country_code VARCHAR,
                event_code VARCHAR,
                source_url VARCHAR,
                goldstein_scale DOUBLE,
                avg_tone DOUBLE,
                num_mentions INTEGER,
                num_sources INTEGER
            )
            """
        )
        connection.execute(
            """
            INSERT INTO stg_gdelt_event VALUES
                (1, DATE '2025-01-01', 'FRA', 'DEU', '042',
                 'https://example.test/discard', 1, 0, 2, 1),
                (2, DATE '2025-01-01', 'FRA', 'DEU', '042',
                 'https://example.test/keep', 1, 0, 2, 1),
                (3, DATE '2025-01-01', 'FRA', 'DEU', '042',
                 'https://example.test/discard', 1, 0, 2, 3),
                (4, DATE '2025-01-01', 'FRA', 'DEU', '042',
                 NULL, 1, 0, 2, 1),
                (5, DATE '2025-01-01', 'FRA', 'DEU', '042',
                 '   ', 1, 0, 2, 1)
            """
        )
        # No mention: media_count stays NULL, which does not affect the relevance filter under test.
        connection.execute(
            "CREATE TABLE stg_gdelt_mention (gdelt_event_id BIGINT, source_name VARCHAR)"
        )
        connection.execute("CREATE TABLE dim_date (date_key DATE)")
        connection.execute("INSERT INTO dim_date VALUES (DATE '2025-01-01')")
        connection.execute(
            "CREATE TABLE dim_country (country_key INTEGER, cameo_code VARCHAR)"
        )
        connection.execute("INSERT INTO dim_country VALUES (1, 'FRA'), (2, 'DEU')")
        connection.execute(
            "CREATE TABLE dim_event_type (event_type_key INTEGER, cameo_code VARCHAR)"
        )
        connection.execute("INSERT INTO dim_event_type VALUES (1, '042')")
        # The decision is per event: event 3 has the URL of event 1, but its other articles keep it.
        # Events 4 and 5 have no event decision (no article, or outside every visit window): they are kept.
        connection.execute(
            "CREATE TABLE event_relevance (gdelt_event_id BIGINT, decision VARCHAR)"
        )
        connection.execute(
            "INSERT INTO event_relevance VALUES (1, 'discard'), (2, 'keep'), (3, 'keep')"
        )

        connection.execute(FACT_SQL.read_text(encoding="utf-8"))

        assert connection.execute(
            "SELECT gdelt_event_id FROM stg_fact_gdelt ORDER BY gdelt_event_id"
        ).fetchall() == [(2,), (3,), (4,), (5,)]
