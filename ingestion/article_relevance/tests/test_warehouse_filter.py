from __future__ import annotations

import threading
from threading import Barrier
from pathlib import Path

import duckdb
import pytest

from ingestion.article_relevance import warehouse_filter
from ingestion.article_relevance.classifier import (
    PROMPT_VERSION,
    Classification,
    OllamaUnavailableError,
)
from ingestion.article_relevance.fetcher import ArticleFetchResult


MENTION_DDL = """
CREATE TABLE stg_gdelt_mention (
    gdelt_event_id BIGINT,
    mention_time TIMESTAMP,
    source_name VARCHAR,
    mention_url VARCHAR,
    mention_type INTEGER,
    confidence INTEGER
)
"""


def _add_visit_window(connection: duckdb.DuckDBPyConnection) -> None:
    """Put every event of stg_gdelt_event in the PRE window of one FRA -> DEU visit, with no mention.

    The classifier only reads events of a visit window; tests that are not about that rule get one that covers them all.
    Events get an id from their row number; rows inserted afterwards give their own.
    """
    connection.execute(
        "ALTER TABLE stg_gdelt_event ADD COLUMN actor1_country_code VARCHAR DEFAULT 'FRA'"
    )
    connection.execute(
        "ALTER TABLE stg_gdelt_event ADD COLUMN actor2_country_code VARCHAR DEFAULT 'DEU'"
    )
    connection.execute(
        "ALTER TABLE stg_gdelt_event ADD COLUMN event_date DATE DEFAULT DATE '2025-01-05'"
    )
    connection.execute("ALTER TABLE stg_gdelt_event ADD COLUMN gdelt_event_id BIGINT")
    connection.execute("UPDATE stg_gdelt_event SET gdelt_event_id = rowid + 1")
    connection.execute(MENTION_DDL)
    connection.execute(
        "CREATE TABLE dim_country AS "
        "SELECT * FROM (VALUES (1, 'FRA'), (2, 'DEU'), (3, 'ITA')) AS t(country_key, cameo_code)"
    )
    connection.execute(
        """
        CREATE TABLE fact_visit AS
        SELECT 1 AS visitor_country_key, 2 AS host_country_key,
               DATE '2025-01-01' AS pre_window_start,  DATE '2025-01-15' AS pre_window_end,
               DATE '2025-01-17' AS post_window_start, DATE '2025-01-31' AS post_window_end
        """
    )


def _create_build_database(path: Path) -> None:
    with duckdb.connect(str(path)) as connection:
        connection.execute(
            """
            CREATE TABLE stg_gdelt_event (
                source_url VARCHAR,
                num_sources INTEGER
            )
            """
        )
        connection.execute(
            """
            INSERT INTO stg_gdelt_event VALUES
                ('https://example.test/keep', 1),
                ('https://example.test/keep', 1),
                ('https://example.test/discard', 1),
                ('https://example.test/multiple-sources', 3),
                (NULL, 1),
                ('   ', 1)
            """
        )
        _add_visit_window(connection)


def test_classifies_unique_article_urls_and_caches_results(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    _create_build_database(build_path)
    fetched_urls: list[str] = []
    classified_urls: list[str] = []

    monkeypatch.setattr(
        warehouse_filter,
        "check_model_available",
        lambda *_args: None,
    )

    def fake_fetch(url: str, **_kwargs) -> ArticleFetchResult:
        fetched_urls.append(url)
        if url.endswith("discard"):
            return ArticleFetchResult(
                requested_url=url,
                final_url=None,
                status="http_error",
                http_status=403,
            )
        return ArticleFetchResult(
            requested_url=url,
            final_url=url,
            status="ok",
            title="Story",
            text="Article text. " * 30,
        )

    def fake_classify(**kwargs) -> Classification:
        url = kwargs["article"].source_url
        classified_urls.append(url)
        return Classification("discard" if url.endswith("discard") else "keep")

    monkeypatch.setattr(warehouse_filter, "fetch_article", fake_fetch)
    monkeypatch.setattr(warehouse_filter, "classify_article", fake_classify)

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
    )

    # The two events with the same URL share one classification; the event with several sources is classified too.
    assert summary["events"] == 4
    assert summary["candidate_urls"] == 3
    assert summary["new_classifications"] == 3
    assert summary["cache_hits"] == 0
    assert summary["url_only"] == 1
    assert summary["fetch_failures"] == 1
    assert sorted(fetched_urls) == [
        "https://example.test/discard",
        "https://example.test/keep",
        "https://example.test/multiple-sources",
    ]
    assert sorted(classified_urls) == sorted(fetched_urls)

    with duckdb.connect(str(build_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT url_key, decision, decision_basis "
            "FROM article_relevance_cache ORDER BY url_key"
        ).fetchall() == [
            ("https://example.test/discard", "discard", "url_only"),
            ("https://example.test/keep", "keep", "full_text"),
            ("https://example.test/multiple-sources", "keep", "full_text"),
        ]
        assert connection.execute(
            "SELECT gdelt_event_id, decision FROM event_relevance ORDER BY gdelt_event_id"
        ).fetchall() == [(1, "keep"), (2, "keep"), (3, "discard"), (4, "keep")]
    with duckdb.connect(str(cache_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM article_relevance_cache"
        ).fetchone()[0] == 3


def test_reuses_persistent_cache_on_later_build(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    _create_build_database(build_path)
    with duckdb.connect(str(cache_path)) as connection:
        connection.execute(warehouse_filter.CACHE_TABLE_DDL)
        connection.execute(
            f"""
            INSERT INTO article_relevance_cache (
                url_key, source_url, model, prompt_version, decision,
                decision_basis, fetch_status
            )
            VALUES
                ('https://example.test/keep', 'https://example.test/keep',
                 'qwen3.5:4b', '{PROMPT_VERSION}', 'keep', 'full_text', 'ok'),
                ('https://example.test/discard', 'https://example.test/discard',
                 'qwen3.5:4b', '{PROMPT_VERSION}', 'discard', 'url_only', 'http_error'),
                ('https://example.test/multiple-sources', 'https://example.test/multiple-sources',
                 'qwen3.5:4b', '{PROMPT_VERSION}', 'keep', 'full_text', 'ok')
            """
        )

    monkeypatch.setattr(
        warehouse_filter,
        "check_model_available",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        warehouse_filter,
        "fetch_article",
        lambda *_args, **_kwargs: pytest.fail("Cached URLs must not be fetched again"),
    )
    monkeypatch.setattr(
        warehouse_filter,
        "classify_article",
        lambda **_kwargs: pytest.fail("Cached URLs must not be sent to Ollama again"),
    )

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
    )

    assert summary["cache_hits"] == 3
    assert summary["new_classifications"] == 0
    assert summary["active_cache_rows"] == 3


def test_resumes_completed_classifications_after_interruption(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    _create_build_database(build_path)
    monkeypatch.setattr(
        warehouse_filter,
        "check_model_available",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        warehouse_filter,
        "fetch_article",
        lambda url, **_kwargs: ArticleFetchResult(
            requested_url=url,
            final_url=url,
            status="ok",
            title="Story",
            text="Article text. " * 30,
        ),
    )
    calls: list[str] = []

    def fail_during_classification(**kwargs) -> Classification:
        url = kwargs["article"].source_url
        calls.append(url)
        if len(calls) >= 2:  # Every call after the first, whichever URLs were already in flight.
            raise OllamaUnavailableError("Ollama became unavailable")
        return Classification("keep")

    monkeypatch.setattr(
        warehouse_filter,
        "classify_article",
        fail_during_classification,
    )
    with pytest.raises(OllamaUnavailableError, match="became unavailable"):
        warehouse_filter.classify_staging_articles(
            database_path=build_path,
            cache_database_path=cache_path,
            fetch_delay_seconds=0,
            fetch_workers=1,
            classification_workers=1,
        )

    with duckdb.connect(str(cache_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM article_relevance_cache"
        ).fetchone()[0] == 1

    calls.clear()

    def classify_remaining(**kwargs) -> Classification:
        url = kwargs["article"].source_url
        calls.append(url)
        return Classification("keep")

    monkeypatch.setattr(
        warehouse_filter,
        "classify_article",
        classify_remaining,
    )
    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
        fetch_workers=1,
        classification_workers=1,
    )

    assert summary["cache_hits"] == 1
    assert summary["new_classifications"] == 2
    assert len(calls) == 2


def test_unavailable_ollama_fails_before_fetching_or_classifying(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    _create_build_database(build_path)

    def fail_check(*_args) -> None:
        raise OllamaUnavailableError("Ollama is offline")

    monkeypatch.setattr(
        warehouse_filter,
        "check_model_available",
        fail_check,
    )
    monkeypatch.setattr(
        warehouse_filter,
        "fetch_article",
        lambda *_args, **_kwargs: pytest.fail(
            "Fetching must not start when Ollama is offline"
        ),
    )
    monkeypatch.setattr(
        warehouse_filter,
        "classify_article",
        lambda **_kwargs: pytest.fail("Classification must not start when Ollama is offline"),
    )

    with pytest.raises(OllamaUnavailableError, match="offline"):
        warehouse_filter.classify_staging_articles(
            database_path=build_path,
            cache_database_path=cache_path,
            fetch_delay_seconds=0,
        )

    with duckdb.connect(str(cache_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM article_relevance_cache"
        ).fetchone()[0] == 0


def test_fetch_and_classification_run_concurrently_with_one_cache_writer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    with duckdb.connect(str(build_path)) as connection:
        connection.execute(
            "CREATE TABLE stg_gdelt_event (source_url VARCHAR, num_sources INTEGER)"
        )
        connection.execute(
            """
            INSERT INTO stg_gdelt_event VALUES
                ('https://first.example/story', 1),
                ('https://second.example/story', 1)
            """
        )
        _add_visit_window(connection)

    monkeypatch.setattr(
        warehouse_filter,
        "check_model_available",
        lambda *_args: None,
    )
    fetch_barrier = Barrier(2)
    classify_barrier = Barrier(2)
    active_fetches = 0
    max_active_fetches = 0
    active_classifications = 0
    max_active_classifications = 0
    lock = threading.Lock()
    cache_writer_threads: list[int] = []
    main_thread = threading.get_ident()

    def fake_fetch(url: str, **_kwargs) -> ArticleFetchResult:
        nonlocal active_fetches, max_active_fetches
        with lock:
            active_fetches += 1
            max_active_fetches = max(max_active_fetches, active_fetches)
        try:
            fetch_barrier.wait(timeout=5)
        finally:
            with lock:
                active_fetches -= 1
        return ArticleFetchResult(
            requested_url=url,
            final_url=url,
            status="ok",
            title="Story",
            text="Article text. " * 30,
        )

    def fake_classify(**_kwargs) -> Classification:
        nonlocal active_classifications, max_active_classifications
        with lock:
            active_classifications += 1
            max_active_classifications = max(
                max_active_classifications,
                active_classifications,
            )
        try:
            classify_barrier.wait(timeout=5)
        finally:
            with lock:
                active_classifications -= 1
        return Classification("keep")

    real_store_cache_row = warehouse_filter._store_cache_row

    def tracked_store_cache_row(connection, row) -> None:
        cache_writer_threads.append(threading.get_ident())
        real_store_cache_row(connection, row)

    monkeypatch.setattr(warehouse_filter, "fetch_article", fake_fetch)
    monkeypatch.setattr(warehouse_filter, "classify_article", fake_classify)
    monkeypatch.setattr(
        warehouse_filter,
        "_store_cache_row",
        tracked_store_cache_row,
    )

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
        fetch_workers=2,
        classification_workers=2,
    )

    assert summary["new_classifications"] == 2
    assert max_active_fetches == 2
    assert max_active_classifications == 2
    assert cache_writer_threads == [main_thread, main_thread]


def test_fetch_order_round_robins_hosts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    urls = [
        "https://a.example/1",
        "https://a.example/2",
        "https://a.example/3",
        "https://b.example/1",
        "https://b.example/2",
        "https://c.example/1",
    ]
    with duckdb.connect(str(build_path)) as connection:
        connection.execute(
            "CREATE TABLE stg_gdelt_event (source_url VARCHAR, num_sources INTEGER)"
        )
        connection.executemany(
            "INSERT INTO stg_gdelt_event VALUES (?, 1)",
            [(url,) for url in urls],
        )
        _add_visit_window(connection)

    monkeypatch.setattr(
        warehouse_filter,
        "check_model_available",
        lambda *_args: None,
    )
    fetched_urls: list[str] = []

    def fake_fetch(url: str, **_kwargs) -> ArticleFetchResult:
        fetched_urls.append(url)
        return ArticleFetchResult(
            requested_url=url,
            final_url=url,
            status="ok",
            title="Story",
            text="Article text. " * 30,
        )

    monkeypatch.setattr(warehouse_filter, "fetch_article", fake_fetch)
    monkeypatch.setattr(
        warehouse_filter,
        "classify_article",
        lambda **_kwargs: Classification("keep"),
    )

    warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
        fetch_workers=1,
        classification_workers=1,
    )

    assert fetched_urls == [
        "https://a.example/1",
        "https://b.example/1",
        "https://c.example/1",
        "https://a.example/2",
        "https://b.example/2",
        "https://a.example/3",
    ]


def test_domain_request_limiter_spaces_requests_per_hostname(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(warehouse_filter.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(warehouse_filter.time, "sleep", fake_sleep)
    limiter = warehouse_filter._DomainRequestRateLimiter(interval_seconds=1.0)

    limiter.wait("https://news.example/first")
    now[0] += 0.25
    limiter.wait("https://news.example/second")
    limiter.wait("https://other.example/story")

    assert sleeps == pytest.approx([0.75])


def test_classifies_only_events_in_a_visit_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Same attribution as v_visit_event: visitor-host pair in either direction, date in the PRE or POST window."""
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    with duckdb.connect(str(build_path)) as connection:
        connection.execute(
            "CREATE TABLE stg_gdelt_event (source_url VARCHAR, num_sources INTEGER)"
        )
        _add_visit_window(connection)
        connection.execute(
            """
            INSERT INTO stg_gdelt_event VALUES
                ('https://example.test/pre',         1, 'FRA', 'DEU', DATE '2025-01-05', 1),
                ('https://example.test/post-host-first', 1, 'DEU', 'FRA', DATE '2025-01-20', 2),
                ('https://example.test/visit-day',   1, 'FRA', 'DEU', DATE '2025-01-16', 3),
                ('https://example.test/too-late',    1, 'FRA', 'DEU', DATE '2025-02-10', 4),
                ('https://example.test/other-pair',  1, 'FRA', 'ITA', DATE '2025-01-05', 5),
                ('https://example.test/no-country',  1, NULL,  'DEU', DATE '2025-01-05', 6)
            """
        )
    fetched_urls: list[str] = []

    monkeypatch.setattr(warehouse_filter, "check_model_available", lambda *_args: None)

    def fake_fetch(url: str, **_kwargs) -> ArticleFetchResult:
        fetched_urls.append(url)
        return ArticleFetchResult(
            requested_url=url,
            final_url=url,
            status="ok",
            title="Story",
            text="Article text. " * 30,
        )

    monkeypatch.setattr(warehouse_filter, "fetch_article", fake_fetch)
    monkeypatch.setattr(
        warehouse_filter,
        "classify_article",
        lambda **_kwargs: Classification("keep"),
    )

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
    )

    assert summary["candidate_urls"] == 2
    assert sorted(fetched_urls) == [
        "https://example.test/post-host-first",
        "https://example.test/pre",
    ]
    with duckdb.connect(str(build_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT url_key FROM article_relevance_cache ORDER BY url_key"
        ).fetchall() == [
            ("https://example.test/post-host-first",),
            ("https://example.test/pre",),
        ]


def _keep_everything(monkeypatch: pytest.MonkeyPatch, fetched_urls: list[str]) -> None:
    monkeypatch.setattr(warehouse_filter, "check_model_available", lambda *_args: None)

    def fake_fetch(url: str, **_kwargs) -> ArticleFetchResult:
        fetched_urls.append(url)
        return ArticleFetchResult(
            requested_url=url, final_url=url, status="ok", title="Story", text="Article text. " * 30
        )

    monkeypatch.setattr(warehouse_filter, "fetch_article", fake_fetch)
    monkeypatch.setattr(warehouse_filter, "classify_article", lambda **_kwargs: Classification("keep"))


def test_selects_source_url_then_the_most_confident_mentions_of_distinct_outlets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    with duckdb.connect(str(build_path)) as connection:
        connection.execute("CREATE TABLE stg_gdelt_event (source_url VARCHAR, num_sources INTEGER)")
        connection.execute("INSERT INTO stg_gdelt_event VALUES ('https://www.a.test/source', 5)")
        _add_visit_window(connection)
        connection.execute(
            """
            INSERT INTO stg_gdelt_mention VALUES
                -- SOURCEURL is also a mention: it is not counted twice and its outlet is taken, even against a
                -- more confident article of the same outlet.
                (1, TIMESTAMP '2025-01-05 12:00', 'a.test', 'https://www.a.test/source', 1, 20),
                (1, TIMESTAMP '2025-01-05 08:00', 'a.test', 'https://www.a.test/other-story', 1, 100),
                -- Within an outlet, the most confident article, even if it is not the oldest.
                (1, TIMESTAMP '2025-01-05 09:00', 'b.test', 'https://b.test/oldest-but-vague', 1, 40),
                (1, TIMESTAMP '2025-01-05 10:00', 'b.test', 'https://b.test/clearest', 1, 60),
                -- Between outlets: the most confident first, the oldest first among equals.
                (1, TIMESTAMP '2025-01-05 13:00', 'd.test', 'https://d.test/later', 1, 100),
                (1, TIMESTAMP '2025-01-05 11:00', 'c.test', 'https://c.test/earlier', 1, 100),
                (1, TIMESTAMP '2025-01-05 07:00', 'f.test', 'https://f.test/beyond-the-cap', 1, 10),
                (1, TIMESTAMP '2025-01-05 07:00', 'e.test', 'not a web mention', 2, 100)
            """
        )
    fetched_urls: list[str] = []
    _keep_everything(monkeypatch, fetched_urls)

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
        max_articles_per_event=4,
    )

    assert summary["event_articles"] == 4
    # The SOURCEURL could be read: the other candidates are not fetched.
    assert fetched_urls == ["https://www.a.test/source"]
    assert summary["urls_by_round"] == [1, 0, 0, 0]
    with duckdb.connect(str(build_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT article_rank, outlet, url_key FROM event_article ORDER BY article_rank"
        ).fetchall() == [
            (1, "a.test", "https://www.a.test/source"),
            (2, "c.test", "https://c.test/earlier"),
            (3, "d.test", "https://d.test/later"),
            (4, "b.test", "https://b.test/clearest"),
        ]
        assert connection.execute(
            "SELECT n_articles_tried, decided_by_rank, decision, decision_basis FROM event_relevance"
        ).fetchall() == [(1, 1, "keep", "full_text")]


def test_max_articles_per_event_caps_the_selection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    with duckdb.connect(str(build_path)) as connection:
        connection.execute("CREATE TABLE stg_gdelt_event (source_url VARCHAR, num_sources INTEGER)")
        # No SOURCEURL: the articles come from the mentions alone.
        connection.execute("INSERT INTO stg_gdelt_event VALUES (NULL, 2)")
        _add_visit_window(connection)
        connection.execute(
            """
            INSERT INTO stg_gdelt_mention VALUES
                (1, TIMESTAMP '2025-01-05 09:00', 'b.test', 'https://b.test/story', 1, 50),
                (1, TIMESTAMP '2025-01-05 08:00', 'a.test', 'https://a.test/story', 1, 50)
            """
        )
    fetched_urls: list[str] = []
    _keep_everything(monkeypatch, fetched_urls)

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
        max_articles_per_event=1,
    )

    assert summary["event_articles"] == 1
    assert fetched_urls == ["https://a.test/story"]


@pytest.mark.parametrize(
    ("articles", "expected"),
    [
        # The first readable article decides, even when a later one would say otherwise.
        ([("discard", "full_text"), ("keep", "full_text")], (1, 0, 1, "discard", "full_text")),
        # A blocked page is passed over; the next readable article decides.
        ([("discard", "url_only"), ("keep", "full_text"), ("discard", "full_text")], (2, 1, 2, "keep", "full_text")),
        # No page could be read: one URL-only keep keeps the event; it is discarded only when every article is.
        ([("discard", "url_only"), ("keep", "url_only")], (2, 2, None, "keep", "url_only")),
        ([("discard", "url_only"), ("discard", "url_only")], (2, 2, None, "discard", "url_only")),
    ],
)
def test_event_decision_comes_from_the_first_readable_article(
    articles: list[tuple[str, str]],
    expected: tuple,
) -> None:
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE event_article (gdelt_event_id BIGINT, url_key VARCHAR, article_rank BIGINT)"
        )
        connection.execute(
            "CREATE TABLE article_relevance_cache (url_key VARCHAR, decision VARCHAR, decision_basis VARCHAR)"
        )
        for rank, (article_decision, article_basis) in enumerate(articles, start=1):
            url = f"https://example.test/{rank}"
            connection.execute("INSERT INTO event_article VALUES (1, ?, ?)", [url, rank])
            connection.execute(
                "INSERT INTO article_relevance_cache VALUES (?, ?, ?)", [url, article_decision, article_basis]
            )

        connection.execute(warehouse_filter.EVENT_RELEVANCE_SQL)

        assert connection.execute(
            "SELECT n_articles_tried, n_unreadable, decided_by_rank, decision, decision_basis FROM event_relevance"
        ).fetchall() == [expected]


def _two_candidates_per_event(path: Path, events: int) -> None:
    """Events 1..n, each with its SOURCEURL https://source.test/<id> and one mention https://mention.test/<id>."""
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE TABLE stg_gdelt_event (source_url VARCHAR, num_sources INTEGER)")
        connection.executemany(
            "INSERT INTO stg_gdelt_event VALUES (?, 2)",
            [(f"https://source.test/{event}",) for event in range(1, events + 1)],
        )
        _add_visit_window(connection)
        connection.executemany(
            "INSERT INTO stg_gdelt_mention VALUES (?, TIMESTAMP '2025-01-05 12:00', 'mention.test', ?, 1, 100)",
            [(event, f"https://mention.test/{event}") for event in range(1, events + 1)],
        )


def _fetch_blocking(monkeypatch: pytest.MonkeyPatch, blocked: set[str], fetched_urls: list[str]) -> None:
    monkeypatch.setattr(warehouse_filter, "check_model_available", lambda *_args: None)

    def fake_fetch(url: str, **_kwargs) -> ArticleFetchResult:
        fetched_urls.append(url)
        if url in blocked:
            return ArticleFetchResult(requested_url=url, final_url=None, status="http_error", http_status=403)
        return ArticleFetchResult(
            requested_url=url, final_url=url, status="ok", title="Story", text="Article text. " * 30
        )

    monkeypatch.setattr(warehouse_filter, "fetch_article", fake_fetch)
    monkeypatch.setattr(
        warehouse_filter,
        "classify_article",
        lambda **kwargs: Classification("keep" if kwargs["article"].text else "discard"),
    )


def test_a_blocked_page_passes_to_the_next_article(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    _two_candidates_per_event(build_path, events=2)
    fetched_urls: list[str] = []
    _fetch_blocking(monkeypatch, {"https://source.test/1"}, fetched_urls)

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=tmp_path / "article_relevance_cache.duckdb",
        fetch_delay_seconds=0,
    )

    # Round 1: both SOURCEURLs; round 2: the mention of event 1 only, since event 2 was read.
    assert summary["urls_by_round"] == [2, 1, 0]
    assert sorted(fetched_urls) == [
        "https://mention.test/1",
        "https://source.test/1",
        "https://source.test/2",
    ]
    with duckdb.connect(str(build_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT gdelt_event_id, n_articles_tried, n_unreadable, decided_by_rank, decision, decision_basis "
            "FROM event_relevance ORDER BY gdelt_event_id"
        ).fetchall() == [
            (1, 2, 1, 2, "keep", "full_text"),
            (2, 1, 0, 1, "keep", "full_text"),
        ]


def test_url_only_decides_when_no_page_can_be_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    build_path = tmp_path / "build.duckdb"
    _two_candidates_per_event(build_path, events=1)
    fetched_urls: list[str] = []
    _fetch_blocking(monkeypatch, {"https://source.test/1", "https://mention.test/1"}, fetched_urls)

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=tmp_path / "article_relevance_cache.duckdb",
        fetch_delay_seconds=0,
    )

    assert summary["urls_by_round"] == [1, 1, 0]
    assert summary["url_only"] == 2
    with duckdb.connect(str(build_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT n_articles_tried, n_unreadable, decided_by_rank, decision, decision_basis FROM event_relevance"
        ).fetchall() == [(2, 2, None, "discard", "url_only")]


def test_a_later_build_resumes_the_rounds_from_the_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A SOURCEURL cached as unreadable sends the next build straight to the next article, without fetching it again."""
    build_path = tmp_path / "build.duckdb"
    cache_path = tmp_path / "article_relevance_cache.duckdb"
    _two_candidates_per_event(build_path, events=1)
    with duckdb.connect(str(cache_path)) as connection:
        connection.execute(warehouse_filter.CACHE_TABLE_DDL)
        connection.execute(
            "INSERT INTO article_relevance_cache (url_key, source_url, model, prompt_version, decision, "
            "decision_basis, fetch_status) VALUES (?, ?, 'qwen3.5:4b', ?, 'keep', 'url_only', 'http_error')",
            ["https://source.test/1", "https://source.test/1", PROMPT_VERSION],
        )
    fetched_urls: list[str] = []
    _fetch_blocking(monkeypatch, set(), fetched_urls)

    summary = warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=cache_path,
        fetch_delay_seconds=0,
    )

    assert fetched_urls == ["https://mention.test/1"]
    assert summary["urls_by_round"] == [0, 1, 0]
    assert summary["cache_hits"] == 1


CONTRACTS = Path(__file__).resolve().parents[3] / "table_contracts"


def test_relevance_tables_match_their_contracts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Columns, order and types of the three tables written by the classifier, against table_contracts/."""
    import yaml

    build_path = tmp_path / "build.duckdb"
    _create_build_database(build_path)
    _keep_everything(monkeypatch, [])
    warehouse_filter.classify_staging_articles(
        database_path=build_path,
        cache_database_path=tmp_path / "article_relevance_cache.duckdb",
        fetch_delay_seconds=0,
    )

    with duckdb.connect(str(build_path), read_only=True) as connection:
        for table in ("article_relevance_cache", "event_article", "event_relevance"):
            contract = yaml.safe_load((CONTRACTS / f"{table}.yml").read_text(encoding="utf-8"))
            actual = connection.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = ? ORDER BY ordinal_position",
                [table],
            ).fetchall()
            assert actual == [(column["name"], column["type"]) for column in contract["columns"]], table
