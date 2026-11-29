from datetime import date
import io
import zipfile

import pytest

from ingestion.gdelt_events import downloader


def test_download_with_retries_retries_invalid_zip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    attempts = 0

    def fake_download(url, destination):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            destination.write_bytes(b"not a zip file")
        else:
            with zipfile.ZipFile(destination, "w") as archive:
                archive.writestr("events.csv", "event")
        return destination.stat().st_size

    monkeypatch.setattr(downloader, "download", fake_download)
    monkeypatch.setattr(downloader.time, "sleep", lambda _: None)

    size, completed_attempts = downloader.download_with_retries(
        "https://example.test/events.zip",
        tmp_path / "events.zip",
    )

    assert size > 0
    assert completed_attempts == 2
    assert attempts == 2


def test_iter_days_includes_both_endpoints_across_months() -> None:
    assert list(downloader.iter_days(date(2024, 12, 31), date(2025, 1, 2))) == [
        date(2024, 12, 31),
        date(2025, 1, 1),
        date(2025, 1, 2),
    ]


def test_iter_days_rejects_reversed_range() -> None:
    with pytest.raises(ValueError, match="end_day must be on or after start_day"):
        list(downloader.iter_days(date(2025, 1, 2), date(2025, 1, 1)))


def test_fetch_masterfilelist_selects_all_days_inclusively(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = "\n".join(
        [
            "100 hash https://example.test/20241230234500.export.CSV.zip",
            "100 hash https://example.test/20241231000000.export.CSV.zip",
            "100 hash https://example.test/20250101234500.export.CSV.zip",
            "100 hash https://example.test/20250102000000.export.CSV.zip",
        ]
    ).encode()

    def fake_urlopen(url: str, timeout: int) -> io.BytesIO:
        assert url == downloader.MASTERFILELIST_URL
        assert timeout == 120
        return io.BytesIO(catalog)

    monkeypatch.setattr(downloader.urllib.request, "urlopen", fake_urlopen)

    entries = downloader.fetch_masterfilelist(date(2024, 12, 31), date(2025, 1, 1))

    assert [entry["timestamp_utc"] for entry in entries] == [
        "20241231000000",
        "20250101234500",
    ]
