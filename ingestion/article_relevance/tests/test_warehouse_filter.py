from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from ingestion.article_relevance import warehouse_filter
from ingestion.article_relevance.classifier import (
    Classification,
    OllamaUnavailableError,
)
from ingestion.article_relevance.fetcher import ArticleFetchResult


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


def test_classifies_unique_single_source_urls_and_caches_results(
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

    def fake_fetch(url: str) -> ArticleFetchResult:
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

    assert summary["eligible_urls"] == 2
    assert summary["new_classifications"] == 2
    assert summary["cache_hits"] == 0
    assert summary["url_only"] == 1
    assert summary["fetch_failures"] == 1
    assert fetched_urls == [
        "https://example.test/discard",
        "https://example.test/keep",
    ]
    assert classified_urls == fetched_urls

    with duckdb.connect(str(build_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT url_key, decision, decision_basis "
            "FROM article_relevance_cache ORDER BY url_key"
        ).fetchall() == [
            ("https://example.test/discard", "discard", "url_only"),
            ("https://example.test/keep", "keep", "full_text"),
        ]
    with duckdb.connect(str(cache_path), read_only=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM article_relevance_cache"
        ).fetchone()[0] == 2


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
            """
            INSERT INTO article_relevance_cache (
                url_key, source_url, model, prompt_version, decision,
                decision_basis, fetch_status
            )
            VALUES
                ('https://example.test/keep', 'https://example.test/keep',
                 'qwen3.5:4b', 'article-relevance-v1', 'keep', 'full_text', 'ok'),
                ('https://example.test/discard', 'https://example.test/discard',
                 'qwen3.5:4b', 'article-relevance-v1', 'discard', 'url_only', 'http_error')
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
        lambda *_args: pytest.fail("Cached URLs must not be fetched again"),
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

    assert summary["cache_hits"] == 2
    assert summary["new_classifications"] == 0
    assert summary["active_cache_rows"] == 2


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
        lambda url: ArticleFetchResult(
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
        if len(calls) == 2:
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
    )

    assert summary["cache_hits"] == 1
    assert summary["new_classifications"] == 1
    assert len(calls) == 1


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
        lambda *_args: pytest.fail("Fetching must not start when Ollama is offline"),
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
