from __future__ import annotations

import duckdb
import pytest

from warehouse.staging.visit_pair_scope import scope_gdelt_to_visit_pairs


def _create_scope_tables(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute(
        """
        CREATE TABLE stg_gdelt_event (
            gdelt_event_id BIGINT,
            actor1_country_code VARCHAR,
            actor2_country_code VARCHAR,
            source_url VARCHAR,
            num_sources INTEGER
        )
        """
    )
    connection.execute(
        """
        INSERT INTO stg_gdelt_event VALUES
            (1, 'FRA', 'DEU', 'https://example.test/fr-de', 1),
            (2, 'DEU', 'FRA', 'https://example.test/de-fr', 1),
            (3, 'FRA', 'ITA', 'https://example.test/fr-it', 1),
            (4, 'USA', 'CAN', NULL, 3)
        """
    )
    connection.execute(
        """
        CREATE TABLE dim_country (
            country_key INTEGER,
            cameo_code VARCHAR
        )
        """
    )
    connection.execute(
        """
        INSERT INTO dim_country VALUES
            (1, 'FRA'), (2, 'DEU'), (3, 'ITA'), (4, 'USA'), (5, 'CAN')
        """
    )
    connection.execute(
        """
        CREATE TABLE fact_visit (
            visitor_country_key INTEGER,
            host_country_key INTEGER
        )
        """
    )
    connection.execute(
        "INSERT INTO fact_visit VALUES (1, 2), (1, 2)"
    )


def test_scope_keeps_only_visit_pairs_in_either_actor_order() -> None:
    with duckdb.connect(":memory:") as connection:
        _create_scope_tables(connection)

        summary = scope_gdelt_to_visit_pairs(connection)

        assert summary == {
            "visit_country_pairs": 1,
            "events_before": 4,
            "events_after": 2,
            "events_removed": 2,
            "eligible_urls_before": 3,
            "eligible_urls_after": 2,
            "eligible_urls_removed": 1,
        }
        assert connection.execute(
            "SELECT gdelt_event_id FROM stg_gdelt_event ORDER BY gdelt_event_id"
        ).fetchall() == [(1,), (2,)]


def test_scope_fails_without_visit_pairs_and_rolls_back() -> None:
    with duckdb.connect(":memory:") as connection:
        _create_scope_tables(connection)
        connection.execute("DELETE FROM fact_visit")

        with pytest.raises(RuntimeError, match="no visit country pairs"):
            scope_gdelt_to_visit_pairs(connection)

        assert connection.execute(
            "SELECT count(*) FROM stg_gdelt_event"
        ).fetchone()[0] == 4
