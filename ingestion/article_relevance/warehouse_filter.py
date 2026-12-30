"""Judge the GDELT events of the visit windows on their first readable article and persist the decisions."""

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
# from the most confident (GDELT Confidence: how clearly the article describes the event), the oldest first among
# equals, one per outlet. Writes event_article (gdelt_event_id, url_key, outlet, article_rank) into the build
# file; needs stg_gdelt_mention, dim_country and fact_visit.
EVENT_ARTICLE_SQL = f"""
CREATE OR REPLACE TABLE event_article AS
WITH window_events AS ({WINDOW_EVENTS_SQL}),
candidates AS (
    SELECT gdelt_event_id, trim(source_url) AS url_key, NULL::VARCHAR AS source_name,
           0 AS priority, NULL::INTEGER AS confidence, NULL::TIMESTAMP AS mention_time
    FROM window_events
    WHERE source_url IS NOT NULL AND trim(source_url) <> ''
    UNION ALL
    SELECT m.gdelt_event_id, trim(m.mention_url), m.source_name, 1, m.confidence, m.mention_time
    FROM stg_gdelt_mention AS m
    JOIN window_events AS w ON w.gdelt_event_id = m.gdelt_event_id
    WHERE m.mention_type = 1  -- web: the identifier is a URL
      AND m.mention_url IS NOT NULL AND trim(m.mention_url) <> ''
),
by_url AS (
    -- SOURCEURL is usually one of the mentions too: one row per article, which takes the outlet of its mention.
    SELECT gdelt_event_id, url_key, max(source_name) AS source_name,
           min(priority) AS priority, max(confidence) AS confidence, min(mention_time) AS mention_time
    FROM candidates
    GROUP BY gdelt_event_id, url_key
),
by_outlet AS (
    SELECT gdelt_event_id, url_key, priority, confidence, mention_time,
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
        PARTITION BY gdelt_event_id, outlet
        ORDER BY priority, confidence DESC NULLS LAST, mention_time NULLS LAST, url_key
    ) = 1
)
SELECT gdelt_event_id, url_key, outlet,
       row_number() OVER (
           PARTITION BY gdelt_event_id
           ORDER BY priority, confidence DESC NULLS LAST, mention_time NULLS LAST, url_key
       ) AS article_rank
FROM one_per_outlet
QUALIFY article_rank <= $max_articles
"""

# The URLs to classify in one round: the article of rank $article_rank of the events that no earlier article could
# decide on its text, unless the URL is already cached. Needs event_article and the cache attached as relevance_cache.
PENDING_URLS_SQL = """
CREATE OR REPLACE TEMP TABLE article_relevance_work AS
WITH active_cache AS (
    SELECT url_key, decision_basis
    FROM relevance_cache.main.article_relevance_cache
    WHERE model = $model AND prompt_version = $prompt_version
),
decided_events AS (
    SELECT DISTINCT a.gdelt_event_id
    FROM event_article AS a
    JOIN active_cache AS c ON c.url_key = a.url_key
    WHERE a.article_rank < $article_rank
      AND c.decision_basis = 'full_text'
),
pending_urls AS (
    SELECT DISTINCT a.url_key
    FROM event_article AS a
    WHERE a.article_rank = $article_rank
      AND a.gdelt_event_id NOT IN (SELECT gdelt_event_id FROM decided_events)
      AND a.url_key NOT IN (SELECT url_key FROM active_cache)
),
urls_by_host AS (
    SELECT
        url_key,
        regexp_extract(lower(url_key), '^https?://(?:[^/@]+@)?(\\[[^]]+\\]|[^/:?#]+)', 1) AS host_key
    FROM pending_urls
)
-- Interleaved by host, so that the per-host delay does not hold the workers on one site.
SELECT url_key, host_key, row_number() OVER (PARTITION BY host_key ORDER BY url_key) AS host_position
FROM urls_by_host
"""

# Events the rounds left without a decision: no full-text article and at least one article never classified. Must be
# 0 after the rounds; needs event_article and article_relevance_cache in the build file.
UNDECIDED_EVENTS_SQL = """
SELECT count(*)
FROM (
    SELECT a.gdelt_event_id
    FROM event_article AS a
    LEFT JOIN article_relevance_cache AS c ON c.url_key = a.url_key
    GROUP BY a.gdelt_event_id
    HAVING NOT coalesce(bool_or(c.decision_basis = 'full_text'), FALSE)
       AND count(c.url_key) < count(*)
)
"""

# One decision per event. The first article whose text could be read decides; the articles after it are not read.
# When no page gave a usable text, the URL-only decisions of all its articles apply: the event is discarded only when
# every article is. Needs event_article and article_relevance_cache in the build file.
EVENT_RELEVANCE_SQL = """
CREATE OR REPLACE TABLE event_relevance AS
WITH judged AS (
    SELECT a.gdelt_event_id, a.article_rank, r.decision, r.decision_basis
    FROM event_article AS a
    JOIN article_relevance_cache AS r ON r.url_key = a.url_key
),
first_text AS (
    SELECT gdelt_event_id, min(article_rank) AS decided_by_rank
    FROM judged
    WHERE decision_basis = 'full_text'
    GROUP BY gdelt_event_id
),
tried AS (
    -- A later article may be cached because another event read it; it was not tried for this event.
    SELECT j.*, f.decided_by_rank
    FROM judged AS j
    LEFT JOIN first_text AS f ON f.gdelt_event_id = j.gdelt_event_id
    WHERE f.decided_by_rank IS NULL OR j.article_rank <= f.decided_by_rank
)
SELECT gdelt_event_id,
       count(*)                                              AS n_articles_tried,
       count(*) FILTER (WHERE decision_basis = 'url_only')   AS n_unreadable,
       any_value(decided_by_rank)                            AS decided_by_rank,
       CASE
           WHEN any_value(decided_by_rank) IS NOT NULL
               THEN any_value(decision) FILTER (WHERE article_rank = decided_by_rank)
           WHEN count(*) FILTER (WHERE decision = 'keep') > 0 THEN 'keep'
           ELSE 'discard'
       END                                                   AS decision,
       CASE WHEN any_value(decided_by_rank) IS NOT NULL THEN 'full_text' ELSE 'url_only' END AS decision_basis
FROM tried
GROUP BY gdelt_event_id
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


def _classify_pending(
    connection: duckdb.DuckDBPyConnection,
    *,
    cache_database_path: Path,
    pending_count: int,
    base_url: str,
    model: str,
    fetch_delay_seconds: float,
    fetch_workers: int,
    classification_workers: int,
) -> dict[str, int | float]:
    """Fetch and classify the URLs of article_relevance_work; each decision is stored in the cache once made."""
    classified = 0
    kept = 0
    discarded = 0
    fetch_failures = 0
    url_only = 0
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

    return {
        "classified": classified,
        "kept": kept,
        "discarded": discarded,
        "url_only": url_only,
        "fetch_failures": fetch_failures,
        "fetch_seconds": fetch_seconds,
        "classification_seconds": classification_seconds,
        "cache_seconds": cache_seconds,
    }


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
) -> dict[str, int | float | str | list[int]]:
    """Judge each event of a visit window on its first readable article, then decide it (event_relevance).

    The candidate articles of an event are chosen by EVENT_ARTICLE_SQL and kept in event_article. They are tried in
    rounds, by article_rank: round 1 classifies the first article of every event, round 2 the second article of the
    events whose first page gave no usable text (captcha, paywall, error), and so on up to max_articles_per_event.
    A URL shared by several events is classified once.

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
    totals: dict[str, int | float] = {
        "classified": 0,
        "kept": 0,
        "discarded": 0,
        "url_only": 0,
        "fetch_failures": 0,
        "fetch_seconds": 0.0,
        "classification_seconds": 0.0,
        "cache_seconds": 0.0,
    }
    urls_by_round: list[int] = []
    with duckdb.connect(str(database_path)) as connection:
        connection.execute(EVENT_ARTICLE_SQL, {"max_articles": max_articles_per_event})
        event_count, article_count, candidate_url_count = connection.execute(
            "SELECT count(DISTINCT gdelt_event_id), count(*), count(DISTINCT url_key) FROM event_article"
        ).fetchone()
        logger.info(
            "Article relevance: %d events in a visit window, %d candidate articles (at most %d per event), "
            "%d unique URLs.",
            event_count,
            article_count,
            max_articles_per_event,
            candidate_url_count,
        )
        logger.info(
            "Article relevance workers: %d fetch, %d classify; "
            "%.2fs minimum interval per hostname.",
            fetch_workers,
            classification_workers,
            fetch_delay_seconds,
        )
        if event_count:
            check_model_available(base_url, model)

        for article_rank in range(1, max_articles_per_event + 1):
            # The cache is read here and written by _classify_pending: attach it only while the round is planned.
            connection.execute(f"ATTACH '{cache_path}' AS relevance_cache (READ_ONLY)")
            connection.execute(
                PENDING_URLS_SQL,
                {"model": model, "prompt_version": PROMPT_VERSION, "article_rank": article_rank},
            )
            connection.execute("DETACH relevance_cache")
            pending_count = connection.execute(
                "SELECT count(*) FROM article_relevance_work"
            ).fetchone()[0]
            urls_by_round.append(pending_count)
            logger.info(
                "Article relevance round %d/%d: %d new URLs to classify.",
                article_rank,
                max_articles_per_event,
                pending_count,
            )
            if not pending_count:
                continue
            round_totals = _classify_pending(
                connection,
                cache_database_path=cache_database_path,
                pending_count=pending_count,
                base_url=base_url,
                model=model,
                fetch_delay_seconds=fetch_delay_seconds,
                fetch_workers=fetch_workers,
                classification_workers=classification_workers,
            )
            for key, value in round_totals.items():
                totals[key] += value

    copied = _copy_active_cache_to_build(
        database_path=database_path,
        cache_database_path=cache_database_path,
        model=model,
    )
    with duckdb.connect(str(database_path)) as connection:
        undecided = connection.execute(UNDECIDED_EVENTS_SQL).fetchone()[0]
        if undecided:
            raise RuntimeError(
                f"Article relevance cache is incomplete: {undecided} events have neither a full-text decision "
                "nor a decision for each of their articles."
            )
        connection.execute(EVENT_RELEVANCE_SQL)
        event_discards, full_text_events = connection.execute(
            "SELECT count(*) FILTER (WHERE decision = 'discard'), "
            "count(*) FILTER (WHERE decision_basis = 'full_text') FROM event_relevance"
        ).fetchone()

    summary: dict[str, int | float | str | list[int]] = {
        "events": event_count,
        "event_articles": article_count,
        "candidate_urls": candidate_url_count,
        "urls_by_round": urls_by_round,
        "cache_hits": copied - totals["classified"],
        "new_classifications": totals["classified"],
        "kept": totals["kept"],
        "discarded": totals["discarded"],
        "url_only": totals["url_only"],
        "fetch_failures": totals["fetch_failures"],
        "active_cache_rows": copied,
        "discarded_events": event_discards,
        "full_text_events": full_text_events,
        "fetch_seconds": round(totals["fetch_seconds"], 3),
        "classification_seconds": round(totals["classification_seconds"], 3),
        "cache_seconds": round(totals["cache_seconds"], 3),
        "model": model,
        "prompt_version": PROMPT_VERSION,
    }
    logger.info("Article relevance task complete: %s", summary)
    return summary
