"""Fetch an article URL and extract its main text without classifying it."""

from __future__ import annotations

import ipaddress
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin, urlsplit

import requests
import trafilatura


FetchStatus = Literal[
    "ok",
    "invalid_url",
    "unsafe_url",
    "dns_error",
    "request_error",
    "http_error",
    "redirect_error",
    "unsupported_content_type",
    "too_large",
    "decode_error",
    "empty_extraction",
]

DEFAULT_TIMEOUT = (5.0, 20.0)
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BACKOFF_SECONDS = 0.5
USER_AGENT = "Diplomap/1.0 (article relevance research)"
HTML_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
RETRYABLE_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}
REQUEST_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.8",
}


@dataclass(frozen=True)
class ArticleFetchResult:
    requested_url: str
    final_url: str | None
    status: FetchStatus
    title: str | None = None
    text: str | None = None
    http_status: int | None = None
    error: str | None = None


class _UnsafeURL(ValueError):
    pass


class _InvalidURL(ValueError):
    pass


def _get_with_retries(
    url: str,
    *,
    timeout: tuple[float, float],
    max_attempts: int,
    retry_backoff_seconds: float,
    request_rate_limiter: Callable[[str], None] | None,
) -> requests.Response:
    for attempt in range(max_attempts):
        if request_rate_limiter is not None:
            request_rate_limiter(url)
        try:
            response = requests.get(
                url,
                headers=REQUEST_HEADERS,
                timeout=timeout,
                allow_redirects=False,
                stream=True,
            )
        except requests.RequestException:
            if attempt + 1 == max_attempts:
                raise
            time.sleep(retry_backoff_seconds * (2**attempt))
            continue

        if (
            response.status_code not in RETRYABLE_HTTP_STATUSES
            or attempt + 1 == max_attempts
        ):
            return response

        response.close()
        time.sleep(retry_backoff_seconds * (2**attempt))

    raise RuntimeError("Request retry loop exited unexpectedly.")


def _validate_public_url(url: str) -> None:
    if not isinstance(url, str) or not url.strip():
        raise _InvalidURL("URL is empty")

    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as error:
        raise _InvalidURL(f"Malformed URL: {error}") from error

    if parsed.scheme.lower() not in {"http", "https"}:
        raise _InvalidURL("Only HTTP and HTTPS URLs are allowed")
    if not parsed.hostname:
        raise _InvalidURL("URL has no hostname")
    if parsed.username is not None or parsed.password is not None:
        raise _InvalidURL("URLs containing credentials are not allowed")

    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise _UnsafeURL("Localhost URLs are not allowed")

    try:
        addresses = {str(ipaddress.ip_address(hostname))}
    except ValueError:
        try:
            addresses = {
                result[4][0].split("%", 1)[0]
                for result in socket.getaddrinfo(
                    hostname,
                    port or (443 if parsed.scheme.lower() == "https" else 80),
                    type=socket.SOCK_STREAM,
                )
            }
        except UnicodeError as error:
            raise _InvalidURL(f"Invalid hostname: {error}") from error
        except socket.gaierror as error:
            raise OSError(f"Could not resolve hostname: {hostname}") from error

    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise _UnsafeURL("URL resolves to a non-public IP address")


def _failure(
    requested_url: str,
    status: FetchStatus,
    error: str,
    *,
    final_url: str | None = None,
    http_status: int | None = None,
) -> ArticleFetchResult:
    return ArticleFetchResult(
        requested_url=requested_url,
        final_url=final_url,
        status=status,
        http_status=http_status,
        error=error,
    )


def fetch_article(
    url: str,
    *,
    timeout: tuple[float, float] = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
    request_rate_limiter: Callable[[str], None] | None = None,
) -> ArticleFetchResult:
    """Fetch a public HTML page and return its extracted title and main text.

    Network and extraction failures are returned with an explicit status so the
    caller can classify them as uncertain instead of treating them as irrelevant.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    if retry_backoff_seconds < 0:
        raise ValueError("retry_backoff_seconds must be non-negative")

    current_url = url
    visited_urls: set[str] = set()

    for redirect_count in range(max_redirects + 1):
        try:
            _validate_public_url(current_url)
        except _InvalidURL as error:
            return _failure(url, "invalid_url", str(error), final_url=current_url)
        except _UnsafeURL as error:
            return _failure(url, "unsafe_url", str(error), final_url=current_url)
        except OSError as error:
            return _failure(url, "dns_error", str(error), final_url=current_url)

        normalized_url = current_url.split("#", 1)[0]
        if normalized_url in visited_urls:
            return _failure(
                url,
                "redirect_error",
                "Redirect loop detected",
                final_url=current_url,
            )
        visited_urls.add(normalized_url)

        try:
            response = _get_with_retries(
                current_url,
                timeout=timeout,
                max_attempts=max_attempts,
                retry_backoff_seconds=retry_backoff_seconds,
                request_rate_limiter=request_rate_limiter,
            )
        except requests.RequestException as error:
            return _failure(
                url,
                "request_error",
                f"{type(error).__name__}: {error}",
                final_url=current_url,
            )

        try:
            if response.status_code in REDIRECT_STATUSES:
                location = response.headers.get("Location")
                if not location:
                    return _failure(
                        url,
                        "redirect_error",
                        "Redirect response has no Location header",
                        final_url=current_url,
                        http_status=response.status_code,
                    )
                if redirect_count == max_redirects:
                    return _failure(
                        url,
                        "redirect_error",
                        f"Exceeded {max_redirects} redirects",
                        final_url=current_url,
                        http_status=response.status_code,
                    )
                current_url = urljoin(current_url, location)
                continue

            if not 200 <= response.status_code < 300:
                return _failure(
                    url,
                    "http_error",
                    f"HTTP {response.status_code}",
                    final_url=current_url,
                    http_status=response.status_code,
                )

            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if content_type and content_type not in HTML_CONTENT_TYPES:
                return _failure(
                    url,
                    "unsupported_content_type",
                    f"Expected HTML, received {content_type}",
                    final_url=current_url,
                    http_status=response.status_code,
                )

            chunks: list[bytes] = []
            total_bytes = 0
            try:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        return _failure(
                            url,
                            "too_large",
                            f"Response exceeds {max_bytes} bytes",
                            final_url=current_url,
                            http_status=response.status_code,
                        )
                    chunks.append(chunk)
            except requests.RequestException as error:
                return _failure(
                    url,
                    "request_error",
                    f"{type(error).__name__}: {error}",
                    final_url=current_url,
                )
            encoding = response.encoding or "utf-8"
        finally:
            response.close()

        try:
            html = b"".join(chunks).decode(encoding, errors="replace")
        except LookupError as error:
            return _failure(
                url,
                "decode_error",
                f"Unknown response encoding {encoding!r}: {error}",
                final_url=current_url,
                http_status=response.status_code,
            )

        document = trafilatura.bare_extraction(
            html,
            url=current_url,
            favor_precision=True,
            include_comments=False,
            include_tables=False,
        )
        if document is None or not (document.text or "").strip():
            return _failure(
                url,
                "empty_extraction",
                "Trafilatura could not extract article text",
                final_url=current_url,
                http_status=response.status_code,
            )

        metadata = trafilatura.extract_metadata(html, default_url=current_url)
        title = (document.title or (metadata.title if metadata is not None else "") or "").strip() or None
        text = " ".join(document.text.split())
        return ArticleFetchResult(
            requested_url=url,
            final_url=current_url,
            status="ok",
            title=title,
            text=text,
            http_status=response.status_code,
        )

    return _failure(url, "redirect_error", "Redirect limit reached", final_url=current_url)
