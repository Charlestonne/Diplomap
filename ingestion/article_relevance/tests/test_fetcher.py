from __future__ import annotations

import socket
from types import SimpleNamespace

import pytest
import requests

from ingestion.article_relevance import fetcher


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        body: bytes = b"<html>article</html>",
    ) -> None:
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self.body = body
        self.encoding = "utf-8"
        self.closed = False

    def iter_content(self, chunk_size: int):
        assert chunk_size == 64 * 1024
        yield self.body

    def close(self) -> None:
        self.closed = True


def _resolve_public_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        fetcher.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 80))
        ],
    )


def test_fetch_article_extracts_title_and_main_text(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_public_ip(monkeypatch)
    response = FakeResponse()
    monkeypatch.setattr(fetcher.requests, "get", lambda *_args, **_kwargs: response)
    monkeypatch.setattr(
        fetcher.trafilatura,
        "bare_extraction",
        lambda *_args, **_kwargs: SimpleNamespace(
            title="Article title",
            text="  Main\n article   text. ",
        ),
    )

    result = fetcher.fetch_article("https://example.test/story")

    assert result.status == "ok"
    assert result.title == "Article title"
    assert result.text == "Main article text."
    assert result.final_url == "https://example.test/story"
    assert response.closed


def test_fetch_article_uses_metadata_title_when_extractor_has_no_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_public_ip(monkeypatch)
    html = (
        "<html><head><title>Article title</title></head>"
        "<body><article><h1>Article title</h1>"
        "<p>France and Germany held official talks on a bilateral agreement.</p>"
        "<p>The governments said the negotiations would continue next month.</p>"
        "</article></body></html>"
    ).encode()
    response = FakeResponse(body=html)
    monkeypatch.setattr(fetcher.requests, "get", lambda *_args, **_kwargs: response)

    result = fetcher.fetch_article("https://example.test/story")

    assert result.status == "ok"
    assert result.title == "Article title"
    assert "official talks on a bilateral agreement" in result.text


def test_fetch_article_rejects_private_ip_without_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_request(*_args, **_kwargs):
        pytest.fail("A request must not be made to a private address")

    monkeypatch.setattr(fetcher.requests, "get", unexpected_request)

    result = fetcher.fetch_article("http://127.0.0.1/admin")

    assert result.status == "unsafe_url"


def test_fetch_article_reports_invalid_url_without_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_request(*_args, **_kwargs):
        pytest.fail("An invalid URL must not trigger a request")

    monkeypatch.setattr(fetcher.requests, "get", unexpected_request)

    result = fetcher.fetch_article("ftp://example.test/story")

    assert result.status == "invalid_url"


def test_fetch_article_handles_hostname_with_overlong_idna_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_resolution(*_args, **_kwargs):
        raise UnicodeError("label too long")

    def unexpected_request(*_args, **_kwargs):
        pytest.fail("An invalid hostname must not trigger an HTTP request")

    monkeypatch.setattr(fetcher.socket, "getaddrinfo", fail_resolution)
    monkeypatch.setattr(fetcher.requests, "get", unexpected_request)

    result = fetcher.fetch_article(
        "https://www.lex18.comcommunity-seeking-transparency-after-shooting-of-doug-harless/"
    )

    assert result.status == "invalid_url"
    assert "label too long" in result.error


def test_fetch_article_rejects_redirect_to_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_public_ip(monkeypatch)
    response = FakeResponse(status_code=302, headers={"Location": "http://127.0.0.1/admin"})
    requested_urls: list[str] = []

    def fake_get(url: str, **_kwargs) -> FakeResponse:
        requested_urls.append(url)
        return response

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    result = fetcher.fetch_article("https://example.test/story")

    assert result.status == "unsafe_url"
    assert requested_urls == ["https://example.test/story"]
    assert response.closed


def test_fetch_article_reports_http_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_public_ip(monkeypatch)
    response = FakeResponse(status_code=404)
    requested: list[str] = []

    def fake_get(url: str, **_kwargs) -> FakeResponse:
        requested.append(url)
        return response

    monkeypatch.setattr(fetcher.requests, "get", fake_get)

    result = fetcher.fetch_article("https://example.test/missing")

    assert result.status == "http_error"
    assert result.http_status == 404
    assert result.error == "HTTP 404"
    assert response.closed
    assert len(requested) == 1


def test_fetch_article_reports_request_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_public_ip(monkeypatch)

    def fail_request(*_args, **_kwargs):
        raise requests.Timeout("request timed out")

    monkeypatch.setattr(fetcher.requests, "get", fail_request)

    result = fetcher.fetch_article(
        "https://example.test/story",
        max_attempts=1,
    )

    assert result.status == "request_error"
    assert result.error.startswith("Timeout:")


def test_fetch_article_retries_temporary_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_public_ip(monkeypatch)
    responses = [
        FakeResponse(status_code=503),
        FakeResponse(),
    ]
    calls: list[dict] = []

    def fake_get(_url: str, **kwargs) -> FakeResponse:
        calls.append(kwargs)
        return responses.pop(0)

    monkeypatch.setattr(fetcher.requests, "get", fake_get)
    monkeypatch.setattr(fetcher.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        fetcher.trafilatura,
        "bare_extraction",
        lambda *_args, **_kwargs: SimpleNamespace(title="Title", text="Article text"),
    )

    result = fetcher.fetch_article(
        "https://example.test/story",
        max_attempts=2,
        retry_backoff_seconds=0,
    )

    assert result.status == "ok"
    assert len(calls) == 2
    assert responses == []
    assert calls[0]["headers"]["User-Agent"] == fetcher.USER_AGENT
    assert "text/html" in calls[0]["headers"]["Accept"]


def test_fetch_article_retries_temporary_request_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_public_ip(monkeypatch)
    calls = 0

    def fake_get(*_args, **_kwargs) -> FakeResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise requests.Timeout("temporary timeout")
        return FakeResponse()

    monkeypatch.setattr(fetcher.requests, "get", fake_get)
    monkeypatch.setattr(fetcher.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        fetcher.trafilatura,
        "bare_extraction",
        lambda *_args, **_kwargs: SimpleNamespace(title="Title", text="Article text"),
    )

    result = fetcher.fetch_article(
        "https://example.test/story",
        max_attempts=2,
        retry_backoff_seconds=0,
    )

    assert result.status == "ok"
    assert calls == 2


def test_fetch_article_rate_limiter_covers_redirects_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_public_ip(monkeypatch)
    responses = [
        FakeResponse(status_code=302, headers={"Location": "https://redirect.test/story"}),
        FakeResponse(status_code=503),
        FakeResponse(),
    ]
    monkeypatch.setattr(
        fetcher.requests,
        "get",
        lambda *_args, **_kwargs: responses.pop(0),
    )
    monkeypatch.setattr(fetcher.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        fetcher.trafilatura,
        "bare_extraction",
        lambda *_args, **_kwargs: SimpleNamespace(title="Title", text="Article text"),
    )
    limited_urls: list[str] = []

    result = fetcher.fetch_article(
        "https://example.test/story",
        max_attempts=2,
        retry_backoff_seconds=0,
        request_rate_limiter=limited_urls.append,
    )

    assert result.status == "ok"
    assert limited_urls == [
        "https://example.test/story",
        "https://redirect.test/story",
        "https://redirect.test/story",
    ]


def test_fetch_article_reports_stream_errors_and_closes_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_public_ip(monkeypatch)
    response = FakeResponse()

    def fail_stream(chunk_size: int):
        assert chunk_size == 64 * 1024
        raise requests.ConnectionError("connection dropped")

    response.iter_content = fail_stream
    monkeypatch.setattr(fetcher.requests, "get", lambda *_args, **_kwargs: response)

    result = fetcher.fetch_article("https://example.test/story")

    assert result.status == "request_error"
    assert result.error.startswith("ConnectionError:")
    assert response.closed


def test_fetch_article_reports_unknown_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_public_ip(monkeypatch)
    response = FakeResponse()
    response.encoding = "unknown-article-encoding"
    monkeypatch.setattr(fetcher.requests, "get", lambda *_args, **_kwargs: response)
    monkeypatch.setattr(
        fetcher.trafilatura,
        "bare_extraction",
        lambda *_args, **_kwargs: pytest.fail("Undecodable content must not be parsed"),
    )

    result = fetcher.fetch_article("https://example.test/story")

    assert result.status == "decode_error"
    assert "unknown-article-encoding" in result.error
    assert response.closed


def test_fetch_article_rejects_oversized_response(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_public_ip(monkeypatch)
    response = FakeResponse(body=b"x" * 9)
    monkeypatch.setattr(fetcher.requests, "get", lambda *_args, **_kwargs: response)
    monkeypatch.setattr(
        fetcher.trafilatura,
        "bare_extraction",
        lambda *_args, **_kwargs: pytest.fail("Oversized content must not be parsed"),
    )

    result = fetcher.fetch_article("https://example.test/story", max_bytes=8)

    assert result.status == "too_large"
    assert response.closed
