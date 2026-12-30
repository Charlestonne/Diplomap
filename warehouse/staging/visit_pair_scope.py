"""Restrict staged GDELT events to country pairs present in the visit data."""

from __future__ import annotations

import logging

import duckdb


logger = logging.getLogger(__name__)


def scope_gdelt_to_visit_pairs(
    connection: duckdb.DuckDBPyConnection,
) -> dict[str, int]:
    """Keep all GDELT dates for visitor-host pairs represented in fact_visit."""
    required_tables = {"stg_gdelt_event", "fact_visit", "dim_country"}
    existing_tables = {
        row[0]
        for row in connection.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main'"
        ).fetchall()
    }
    missing_tables = sorted(required_tables - existing_tables)
    if missing_tables:
        raise RuntimeError(
            f"Cannot apply visit-pair scope; missing tables: {missing_tables}"
        )

    connection.begin()
    try:
        before_events = connection.execute(
            "SELECT count(*) FROM stg_gdelt_event"
        ).fetchone()[0]
        before_urls = connection.execute(
            """
            SELECT count(DISTINCT trim(source_url))
            FROM stg_gdelt_event
            WHERE num_sources = 1
              AND source_url IS NOT NULL
              AND trim(source_url) <> ''
            """
        ).fetchone()[0]
        connection.execute(
            """
            CREATE OR REPLACE TEMP TABLE visit_country_pairs AS
            SELECT DISTINCT visitor.cameo_code AS visitor_country_code,
                            host.cameo_code AS host_country_code
            FROM fact_visit AS visit
            JOIN dim_country AS visitor
              ON visitor.country_key = visit.visitor_country_key
            JOIN dim_country AS host
              ON host.country_key = visit.host_country_key
            """
        )
        pair_count = connection.execute(
            "SELECT count(*) FROM visit_country_pairs"
        ).fetchone()[0]
        if pair_count == 0:
            raise RuntimeError(
                "Cannot apply visit-pair scope; no visit country pairs matched "
                "the validated visit facts."
            )

        connection.execute(
            """
            DELETE FROM stg_gdelt_event AS event
            WHERE NOT EXISTS (
                SELECT 1
                FROM visit_country_pairs AS pair
                WHERE (
                    event.actor1_country_code = pair.visitor_country_code
                    AND event.actor2_country_code = pair.host_country_code
                ) OR (
                    event.actor1_country_code = pair.host_country_code
                    AND event.actor2_country_code = pair.visitor_country_code
                )
            )
            """
        )
        after_events = connection.execute(
            "SELECT count(*) FROM stg_gdelt_event"
        ).fetchone()[0]
        after_urls = connection.execute(
            """
            SELECT count(DISTINCT trim(source_url))
            FROM stg_gdelt_event
            WHERE num_sources = 1
              AND source_url IS NOT NULL
              AND trim(source_url) <> ''
            """
        ).fetchone()[0]
        connection.commit()
    except Exception:
        connection.rollback()
        raise

    summary = {
        "visit_country_pairs": pair_count,
        "events_before": before_events,
        "events_after": after_events,
        "events_removed": before_events - after_events,
        "eligible_urls_before": before_urls,
        "eligible_urls_after": after_urls,
        "eligible_urls_removed": before_urls - after_urls,
    }
    logger.info("GDELT visit-pair scope applied: %s", summary)
    return summary
