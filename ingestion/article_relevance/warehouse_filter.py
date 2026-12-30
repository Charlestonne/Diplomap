"""Classify the articles of the GDELT events of the visit windows and persist decisions for the warehouse."""

from __future__ import annotations

import logging
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

import duckdb

from ingestion.article_relevance.classifier import (
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    PROMPT_VERSION,
    ArticleContext,
    Classification,
    check_model_available,
    classify_article,
    has_usable_article_text,
)
from ingestion.article_relevance.fetcher import ArticleFetchResult, fetch_article


logger = logging.getLogger(__name__)

DEFAULT_CACHE_DATABASE = Path("/data/warehouse/article_relevance_cache.duckdb")
DEFAULT_FETCH_WORKERS = 4
DEFAULT_CLASSIFICATION_WORKERS = 2
DEFAULT_MAX_ARTICLES_PER_EVENT = 3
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


# Events whose articles are worth classifying: the events of a visit window, attributed as v_visit_event does
# (visitor-host pair in either direction, date in the PRE or POST window), whatever their number of sources. The KPIs
# only read those events, so classifying the rest of stg_gdelt_event would only cost time.
WINDOW_EVENTS_SQL = """
SELECT e.gdelt_event_id, e.source_url
FROM stg_gdelt_event AS e
JOIN dim_country AS c1 ON c1.cameo_code = e.actor1_country_code
JOIN dim_country AS c2 ON c2.cameo_code = e.actor2_country_code
WHERE EXISTS (
    SELECT 1
    FROM fact_visit AS v
    WHERE ((c1.country_key = v.visitor_country_key AND c2.country_key = v.host_country_key)
        OR (c1.country_key = v.host_country_key    AND c2.country_key = v.visitor_country_key))
      AND (e.event_date BETWEEN v.pre_window_start  AND v.pre_window_end
        OR e.event_date BETWEEN v.post_window_start AND v.post_window_end)
)
"""

# Up to max_articles_per_event articles per window event: its SOURCEURL first, then the articles of stg_gdelt_mention
# from the oldest, one per outlet. Writes event_article (gdelt_event_id, url_key, outlet, article_rank) into the build
# file; needs stg_gdelt_mention, dim_country and fact_visit.
EVENT_ARTICLE_SQL = f"""
CREATE OR REPLACE TABLE event_article AS
WITH window_events AS ({WINDOW_EVENTS_SQL}),
candidates AS (
    SELECT gdelt_event_id, trim(source_url) AS url_key, NULL::VARCHAR AS source_name,
           0 AS priority, NULL::TIMESTAMP AS mention_time
    FROM window_events
    WHERE source_url IS NOT NULL AND trim(source_url) <> ''
    UNION ALL
    SELECT m.gdelt_event_id, trim(m.mention_url), m.source_name, 1, m.mention_time
    FROM stg_gdelt_mention AS m
    JOIN window_events AS w ON w.gdelt_event_id = m.gdelt_event_id
    WHERE m.mention_type = 1  -- web: the identifier is a URL
      AND m.mention_url IS NOT NULL AND trim(m.mention_url) <> ''
),
by_url AS (
    -- SOURCEURL is usually one of the mentions too: one row per article, which takes the outlet of its mention.
    SELECT gdelt_event_id, url_key, max(source_name) AS source_name,
           min(priority) AS priority, min(mention_time) AS mention_time
    FROM candidates
    GROUP BY gdelt_event_id, url_key
),
by_outlet AS (
    SELECT gdelt_event_id, url_key, priority, mention_time,
           coalesce(
               lower(source_name),
               regexp_replace(
                   regexp_extract(lower(url_key), '^https?://(?:[^/@]+@)?([^/:?#]+)', 1),
                   '^www[.]', ''
               )
           ) AS outlet
    FROM by_url
),
one_per_outlet AS (
    SELECT *
    FROM by_outlet
    QUALIFY row_number() OVER (
        PARTITION BY gdelt_event_id, outlet ORDER BY priority, mention_time NULLS LAST, url_key
    ) = 1
)
SELECT gdelt_event_id, url_key, outlet,
       row_number() OVER (
           PARTITION BY gdelt_event_id ORDER BY priority, mention_time NULLS LAST, url_key
       ) AS article_rank
FROM one_per_outlet
QUALIFY article_rank <= $max_articles
"""

# One decision per event from the decisions of its articles. A decision read from the article text outranks one guessed
# from the URL alone: one full-text keep keeps the event; otherwise one full-text discard discards it; with URLs only,
# the event is discarded only when every article is. Needs event_article and article_relevance_cache in the build file.
EVENT_RELEVANCE_SQL = """
CREATE OR REPLACE TABLE event_relevance AS
WITH counts AS (
    SELECT a.gdelt_event_id,
           count(*)                                                                      AS n_articles,
           count(*) FILTER (WHERE r.decision_basis = 'full_text' AND r.decision = 'keep')    AS n_full_text_keep,
           count(*) FILTER (WHERE r.decision_basis = 'full_text' AND r.decision = 'discard') AS n_full_text_discard,
           count(*) FILTER (WHERE r.decision_basis = 'url_only'  AND r.decision = 'keep')    AS n_url_only_keep,
           count(*) FILTER (WHERE r.decision_basis = 'url_only'  AND r.decision = 'discard') AS n_url_only_discard
    FROM event_article AS a
    JOIN article_relevance_cache AS r ON r.url_key = a.url_key
    GROUP BY a.gdelt_event_id
)
SELECT *,
       CASE
           WHEN n_full_text_keep > 0    THEN 'keep'
           WHEN n_full_text_discard > 0 THEN 'discard'
           WHEN n_url_only_keep > 0     THEN 'keep'
           ELSE 'discard'
       END AS decision,
       CASE WHEN n_full_text_keep + n_full_text_discard > 0 THEN 'full_text' ELSE 'url_only' END AS decision_basis
FROM counts
"""


class _DomainRequestRateLimiter:
    def __init__(self, interval_seconds: float) -> None:
        self._interval_seconds = interval_seconds
        self._guard = Lock()
        self._locks: dict[str, Lock] = {}
        self._last_request: dict[str, float] = {}

    def wait(self, url: str) -> None:
        try:
            hostname = urlsplit(url).hostname
        except ValueError:
            hostname = None
        if not hostname:
            return

        hostname = hostname.casefold().rstrip(".")
        with self._guard:
            host_lock = self._locks.setdefault(hostname, Lock())

        with host_lock:
            previous_request = self._last_request.get(hostname)
            if previous_request is not None:
                remaining = self._interval_seconds - (
                    time.monotonic() - previous_request
                )
                if remaining > 0:
                    time.sleep(remaining)
            self._last_request[hostname] = time.monotonic()


def _fetch_with_timing(
    url: str,
    request_rate_limiter: _DomainRequestRateLimiter,
) -> tuple[ArticleFetchResult, float]:
    started_at = time.perf_counter()
    result = fetch_article(url, request_rate_limiter=request_rate_limiter.wait)
    return result, time.perf_counter() - started_at


def _classify_with_timing(
    *,
    base_url: str,
    model: str,
    article: ArticleContext,
) -> tuple[Classification, float]:
    started_at = time.perf_counter()
    result = classify_article(base_url=base_url, model=model, article=article)
    return result, time.perf_counter() - started_at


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
                  AND url_key IN (SELECT url_key FROM main.event_article)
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
    fetch_workers: int = DEFAULT_FETCH_WORKERS,
    classification_workers: int = DEFAULT_CLASSIFICATION_WORKERS,
    max_articles_per_event: int = DEFAULT_MAX_ARTICLES_PER_EVENT,
) -> dict[str, int | float | str]:
    """Classify the uncached articles of the events in a visit window, then decide each event (event_relevance).

    The articles of an event are chosen by EVENT_ARTICLE_SQL and kept in event_article; a URL shared by several
    events is classified once.

    Completed decisions are committed to the persistent cache immediately, so
    a task retry resumes without sending already-classified URLs to the model.
    """
    if fetch_delay_seconds < 0:
        raise ValueError("fetch_delay_seconds must be non-negative")
    if fetch_workers < 1:
        raise ValueError("fetch_workers must be at least 1")
    if classification_workers < 1:
        raise ValueError("classification_workers must be at least 1")
    if max_articles_per_event < 1:
        raise ValueError("max_articles_per_event must be at least 1")
    if not database_path.is_file():
        raise FileNotFoundError(f"Build warehouse does not exist: {database_path}")

    _ensure_cache_database(cache_database_path)
    cache_path = _quoted_path(cache_database_path)
    with duckdb.connect(str(database_path)) as connection:
        connection.execute(
            f"ATTACH '{cache_path}' AS relevance_cache (READ_ONLY)"
        )
        connection.execute(EVENT_ARTICLE_SQL, {"max_articles": max_articles_per_event})
        event_count, article_count, eligible_count = connection.execute(
            "SELECT count(DISTINCT gdelt_event_id), count(*), count(DISTINCT url_key) FROM event_article"
        ).fetchone()
        connection.execute(
            """
            CREATE TEMP TABLE article_relevance_work AS
            WITH pending_urls AS (
                SELECT DISTINCT eligible.url_key
                FROM event_article AS eligible
                WHERE NOT EXISTS (
                      SELECT 1
                      FROM relevance_cache.main.article_relevance_cache AS cached
                      WHERE cached.url_key = eligible.url_key
                        AND cached.model = ?
                        AND cached.prompt_version = ?
                  )
            ),
            urls_by_host AS (
                SELECT
                    url_key,
                    regexp_extract(
                        lower(url_key),
                        '^https?://(?:[^/@]+@)?(\\[[^]]+\\]|[^/:?#]+)',
                        1
                    ) AS host_key
                FROM pending_urls
            )
            SELECT
                url_key,
                host_key,
                row_number() OVER (
                    PARTITION BY host_key
                    ORDER BY url_key
                ) AS host_position
            FROM urls_by_host
            """,
            [model, PROMPT_VERSION],
        )
        pending_count = connection.execute(
            "SELECT count(*) FROM article_relevance_work"
        ).fetchone()[0]
        cached_count = eligible_count - pending_count
        connection.execute("DETACH relevance_cache")

        logger.info(
            "Article relevance: %d events in a visit window, %d articles (at most %d per event), "
            "%d unique URLs; %d already cached; %d to classify.",
            event_count,
            article_count,
            max_articles_per_event,
            eligible_count,
            cached_count,
            pending_count,
        )
        logger.info(
            "Article relevance workers: %d fetch, %d classify; "
            "%.2fs minimum interval per hostname.",
            fetch_workers,
            classification_workers,
            fetch_delay_seconds,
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
                    "SELECT url_key FROM article_relevance_work "
                    "ORDER BY host_position, host_key, url_key"
                )
                fetching: dict[Future[tuple[ArticleFetchResult, float]], str] = {}
                classifying: dict[
                    Future[tuple[Classification, float]],
                    tuple[str, str, ArticleFetchResult],
                ] = {}
                request_rate_limiter = _DomainRequestRateLimiter(
                    fetch_delay_seconds
                )
                exhausted = False
                first_error: Exception | None = None
                max_in_flight = fetch_workers + classification_workers
                fetch_seconds = 0.0
                classification_seconds = 0.0
                cache_seconds = 0.0
                fetch_count = 0
                processing_started_at = time.perf_counter()

                with ThreadPoolExecutor(
                    max_workers=fetch_workers,
                    thread_name_prefix="article-fetch",
                ) as fetch_executor, ThreadPoolExecutor(
                    max_workers=classification_workers,
                    thread_name_prefix="article-classify",
                ) as classify_executor:
                    while (
                        fetching
                        or classifying
                        or (not exhausted and first_error is None)
                    ):
                        if first_error is None:
                            while (
                                len(fetching) < fetch_workers
                                and len(fetching) + len(classifying) < max_in_flight
                                and not exhausted
                            ):
                                row = cursor.fetchone()
                                if row is None:
                                    exhausted = True
                                    break
                                url = row[0]
                                future = fetch_executor.submit(
                                    _fetch_with_timing,
                                    url,
                                    request_rate_limiter,
                                )
                                fetching[future] = url

                        pending_futures = tuple(fetching) + tuple(classifying)
                        if not pending_futures:
                            break
                        completed_futures, _ = wait(
                            pending_futures,
                            return_when=FIRST_COMPLETED,
                        )

                        for future in completed_futures:
                            if future in fetching:
                                url = fetching.pop(future)
                                try:
                                    fetched, elapsed = future.result()
                                except Exception as error:
                                    if first_error is None:
                                        first_error = error
                                    continue

                                fetch_count += 1
                                fetch_seconds += elapsed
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

                                if first_error is None:
                                    classify_future = classify_executor.submit(
                                        _classify_with_timing,
                                        base_url=base_url,
                                        model=model,
                                        article=article,
                                    )
                                    classifying[classify_future] = (
                                        url,
                                        basis,
                                        fetched,
                                    )
                                continue

                            url, basis, fetched = classifying.pop(future)
                            try:
                                result, elapsed = future.result()
                            except Exception as error:
                                if first_error is None:
                                    first_error = error
                                continue

                            classification_seconds += elapsed
                            cache_started_at = time.perf_counter()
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
                            cache_seconds += time.perf_counter() - cache_started_at
                            classified += 1
                            if result.decision == "discard":
                                discarded += 1
                            else:
                                kept += 1

                            if (
                                classified % PROGRESS_INTERVAL == 0
                                or classified == pending_count
                            ):
                                elapsed_total = max(
                                    time.perf_counter() - processing_started_at,
                                    0.001,
                                )
                                logger.info(
                                    "Article relevance progress: %d/%d new URLs; "
                                    "%d kept, %d discarded, %d URL-only, "
                                    "%d fetch failures; %.1f URLs/min; "
                                    "avg fetch/limit %.2fs, LLM %.2fs, cache %.3fs.",
                                    classified,
                                    pending_count,
                                    kept,
                                    discarded,
                                    url_only,
                                    fetch_failures,
                                    classified * 60 / elapsed_total,
                                    fetch_seconds / fetch_count if fetch_count else 0,
                                    classification_seconds / classified,
                                    cache_seconds / classified,
                                )

                if first_error is not None:
                    raise first_error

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
    with duckdb.connect(str(database_path)) as connection:
        connection.execute(EVENT_RELEVANCE_SQL)
        event_discards, full_text_events = connection.execute(
            "SELECT count(*) FILTER (WHERE decision = 'discard'), "
            "count(*) FILTER (WHERE decision_basis = 'full_text') FROM event_relevance"
        ).fetchone()

    summary: dict[str, int | float | str] = {
        "events": event_count,
        "event_articles": article_count,
        "eligible_urls": eligible_count,
        "cache_hits": cached_count,
        "new_classifications": classified,
        "kept": kept,
        "discarded": discarded,
        "url_only": url_only,
        "fetch_failures": fetch_failures,
        "active_cache_rows": copied,
        "discarded_events": event_discards,
        "full_text_events": full_text_events,
        "fetch_seconds": round(fetch_seconds, 3) if pending_count else 0.0,
        "classification_seconds": (
            round(classification_seconds, 3) if pending_count else 0.0
        ),
        "cache_seconds": round(cache_seconds, 3) if pending_count else 0.0,
        "model": model,
        "prompt_version": PROMPT_VERSION,
    }
    logger.info("Article relevance task complete: %s", summary)
    return summary
