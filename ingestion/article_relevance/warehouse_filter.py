"""Classify one-source GDELT article URLs and persist decisions for the warehouse."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import duckdb

from ingestion.article_relevance.classifier import (
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    PROMPT_VERSION,
    ArticleContext,
    check_model_available,
    classify_article,
    has_usable_article_text,
)
from ingestion.article_relevance.fetcher import fetch_article


logger = logging.getLogger(__name__)

DEFAULT_CACHE_DATABASE = Path("/data/warehouse/article_relevance_cache.duckdb")
PROGRESS_INTERVAL = 25

CACHE_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS article_relevance_cache (
    url_key VARCHAR NOT NULL,
    source_url VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    prompt_version VARCHAR NOT NULL,
    decision VARCHAR NOT NULL CHECK (decision IN ('keep', 'discard')),
    decision_basis VARCHAR NOT NULL CHECK (decision_basis IN ('full_text', 'url_only')),
    fetch_status VARCHAR NOT NULL,
    fetch_http_status INTEGER,
    final_url VARCHAR,
    classified_at TIMESTAMP NOT NULL DEFAULT current_timestamp,
    PRIMARY KEY (url_key, model, prompt_version)
)
"""


def _cache_key(source_url: str) -> str:
    return source_url.strip()


def _quoted_path(path: Path) -> str:
    return str(path).replace("'", "''")


def _ensure_cache_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(path)) as connection:
        connection.execute(CACHE_TABLE_DDL)


def _store_cache_row(
    connection: duckdb.DuckDBPyConnection,
    row: tuple[str, str, str, str, str, str, str, int | None, str | None],
) -> None:
    connection.begin()
    try:
        connection.execute(
            """
            INSERT INTO article_relevance_cache (
                url_key, source_url, model, prompt_version, decision,
                decision_basis, fetch_status, fetch_http_status, final_url
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (url_key, model, prompt_version) DO UPDATE SET
                source_url = excluded.source_url,
                decision = excluded.decision,
                decision_basis = excluded.decision_basis,
                fetch_status = excluded.fetch_status,
                fetch_http_status = excluded.fetch_http_status,
                final_url = excluded.final_url,
                classified_at = excluded.classified_at
            """,
            row,
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _copy_active_cache_to_build(
    *,
    database_path: Path,
    cache_database_path: Path,
    model: str,
) -> int:
    cache_path = _quoted_path(cache_database_path)
    with duckdb.connect(str(database_path)) as connection:
        connection.execute(
            f"ATTACH '{cache_path}' AS relevance_cache (READ_ONLY)"
        )
        connection.execute(CACHE_TABLE_DDL)
        connection.begin()
        try:
            connection.execute("DELETE FROM main.article_relevance_cache")
            connection.execute(
                """
                INSERT INTO main.article_relevance_cache (
                    url_key, source_url, model, prompt_version, decision,
                    decision_basis, fetch_status, fetch_http_status, final_url,
                    classified_at
                )
                SELECT url_key, source_url, model, prompt_version, decision,
                       decision_basis, fetch_status, fetch_http_status, final_url,
                       classified_at
                FROM relevance_cache.main.article_relevance_cache
                WHERE model = ? AND prompt_version = ?
                  AND url_key IN (
                      SELECT DISTINCT trim(source_url)
                      FROM stg_gdelt_event
                      WHERE num_sources = 1
                        AND source_url IS NOT NULL
                        AND trim(source_url) <> ''
                  )
                """,
                [model, PROMPT_VERSION],
            )
            copied = connection.execute(
                "SELECT count(*) FROM main.article_relevance_cache"
            ).fetchone()[0]
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.execute("DETACH relevance_cache")
    return copied


def classify_staging_articles(
    *,
    database_path: Path,
    cache_database_path: Path = DEFAULT_CACHE_DATABASE,
    base_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_MODEL,
    fetch_delay_seconds: float = 1.0,
) -> dict[str, int | str]:
    """Classify uncached, single-source URLs from stg_gdelt_event.

    Completed decisions are committed to the persistent cache immediately, so
    a task retry resumes without sending already-classified URLs to the model.
    """
    if fetch_delay_seconds < 0:
        raise ValueError("fetch_delay_seconds must be non-negative")
    if not database_path.is_file():
        raise FileNotFoundError(f"Build warehouse does not exist: {database_path}")

    _ensure_cache_database(cache_database_path)
    cache_path = _quoted_path(cache_database_path)
    with duckdb.connect(str(database_path)) as connection:
        connection.execute(
            f"ATTACH '{cache_path}' AS relevance_cache (READ_ONLY)"
        )
        eligible_count = connection.execute(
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
            CREATE TEMP TABLE article_relevance_work AS
            SELECT DISTINCT trim(e.source_url) AS url_key
            FROM stg_gdelt_event AS e
            WHERE e.num_sources = 1
              AND e.source_url IS NOT NULL
              AND trim(e.source_url) <> ''
              AND NOT EXISTS (
                  SELECT 1
                  FROM relevance_cache.main.article_relevance_cache AS cached
                  WHERE cached.url_key = trim(e.source_url)
                    AND cached.model = ?
                    AND cached.prompt_version = ?
              )
            ORDER BY url_key
            """,
            [model, PROMPT_VERSION],
        )
        pending_count = connection.execute(
            "SELECT count(*) FROM article_relevance_work"
        ).fetchone()[0]
        cached_count = eligible_count - pending_count
        connection.execute("DETACH relevance_cache")

        logger.info(
            "Article relevance: %d eligible unique URLs; %d already cached; "
            "%d to classify (NumSources = 1 only).",
            eligible_count,
            cached_count,
            pending_count,
        )
        if eligible_count:
            check_model_available(base_url, model)

        classified = 0
        kept = 0
        discarded = 0
        fetch_failures = 0
        url_only = 0
        if pending_count:
            with duckdb.connect(str(cache_database_path)) as cache_connection:
                cursor = connection.execute(
                    "SELECT url_key FROM article_relevance_work ORDER BY url_key"
                )
                while row := cursor.fetchone():
                    if classified and fetch_delay_seconds:
                        time.sleep(fetch_delay_seconds)
                    url = row[0]
                    fetched = fetch_article(url)
                    usable_text = (
                        fetched.status == "ok"
                        and has_usable_article_text(fetched.text)
                    )
                    if usable_text:
                        article = ArticleContext(
                            source_url=url,
                            title=fetched.title,
                            text=fetched.text or "",
                        )
                        basis = "full_text"
                    else:
                        article = ArticleContext(
                            source_url=url,
                            title=None,
                            text="",
                        )
                        basis = "url_only"
                        url_only += 1
                    if fetched.status != "ok":
                        fetch_failures += 1

                    result = classify_article(
                        base_url=base_url,
                        model=model,
                        article=article,
                    )
                    _store_cache_row(
                        cache_connection,
                        (
                            _cache_key(url),
                            url,
                            model,
                            PROMPT_VERSION,
                            result.decision,
                            basis,
                            fetched.status,
                            fetched.http_status,
                            fetched.final_url,
                        ),
                    )
                    classified += 1
                    if result.decision == "discard":
                        discarded += 1
                    else:
                        kept += 1

                    if (
                        classified % PROGRESS_INTERVAL == 0
                        or classified == pending_count
                    ):
                        logger.info(
                            "Article relevance progress: %d/%d new URLs; "
                            "%d kept, %d discarded, %d URL-only, %d fetch failures.",
                            classified,
                            pending_count,
                            kept,
                            discarded,
                            url_only,
                            fetch_failures,
                        )

    copied = _copy_active_cache_to_build(
        database_path=database_path,
        cache_database_path=cache_database_path,
        model=model,
    )
    if copied != eligible_count:
        raise RuntimeError(
            "Article relevance cache is incomplete: "
            f"{eligible_count} eligible URLs, {copied} active cached decisions."
        )

    summary: dict[str, int | str] = {
        "eligible_urls": eligible_count,
        "cache_hits": cached_count,
        "new_classifications": classified,
        "kept": kept,
        "discarded": discarded,
        "url_only": url_only,
        "fetch_failures": fetch_failures,
        "active_cache_rows": copied,
        "model": model,
        "prompt_version": PROMPT_VERSION,
    }
    logger.info("Article relevance task complete: %s", summary)
    return summary
