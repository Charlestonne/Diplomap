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


CATALOG_BOTH_KINDS = "\n".join(
    [
        "100 hash https://example.test/20250101000000.export.CSV.zip",
        "120 hash https://example.test/20250101000000.mentions.CSV.zip",
        "6500 hash https://example.test/20250101000000.gkg.csv.zip",
        "100 hash https://example.test/20250101001500.export.CSV.zip",
        "120 hash https://example.test/20250101001500.mentions.CSV.zip",
    ]
).encode()


@pytest.mark.parametrize(
    ("kind", "expected_urls"),
    [
        ("export", ["https://example.test/20250101000000.export.CSV.zip",
                    "https://example.test/20250101001500.export.CSV.zip"]),
        ("mentions", ["https://example.test/20250101000000.mentions.CSV.zip",
                      "https://example.test/20250101001500.mentions.CSV.zip"]),
    ],
)
def test_fetch_masterfilelist_selects_only_the_requested_kind(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    expected_urls: list[str],
) -> None:
    monkeypatch.setattr(
        downloader.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(CATALOG_BOTH_KINDS)
    )

    entries = downloader.fetch_masterfilelist(date(2025, 1, 1), date(2025, 1, 1), kind)

    assert [entry["url"] for entry in entries] == expected_urls


def test_fetch_masterfilelist_rejects_an_unknown_kind() -> None:
    with pytest.raises(ValueError, match="Unknown GDELT file kind"):
        downloader.fetch_masterfilelist(date(2025, 1, 1), date(2025, 1, 1), "gkg")


def test_download_range_names_mentions_files_after_their_kind(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("20250101000000.mentions.CSV", "mention")
    payload = content.getvalue()
    md5 = downloader.hashlib.md5(payload).hexdigest()

    def fake_fetch(start_day, end_day, kind):
        assert kind == "mentions"
        return [{
            "timestamp_utc": "20250101000000",
            "expected_size_bytes": len(payload),
            "expected_md5": md5,
            "url": "https://example.test/20250101000000.mentions.CSV.zip",
        }]

    def fake_download(url, destination):
        destination.write_bytes(payload)
        return len(payload)

    monkeypatch.setattr(downloader, "fetch_masterfilelist", fake_fetch)
    monkeypatch.setattr(downloader, "download", fake_download)

    rows = downloader.download_range(tmp_path, date(2025, 1, 1), date(2025, 1, 1), False, "mentions")
    downloader.write_manifest(tmp_path, rows, "mentions")

    assert [row["file"] for row in rows] == ["2025-01-01/20250101000000.mentions.CSV.zip"]
    assert rows[0]["status"] == "downloaded" and rows[0]["integrity_ok"]
    metadata = downloader.json.loads((tmp_path / "manifest_metadata.json").read_text())
    assert metadata["file_kind"] == "mentions"
    assert metadata["verified_file_count"] == 1


def test_missing_days_separates_known_source_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(downloader, "KNOWN_SOURCE_GAPS", ((date(2025, 6, 15), date(2025, 6, 16)),))
    rows = [{"date_utc": "2025-06-14"}, {"date_utc": "2025-06-18"}]

    unexpected, known_gaps = downloader.missing_days(date(2025, 6, 14), date(2025, 6, 18), rows)

    assert unexpected == ["2025-06-17"]
    assert known_gaps == ["2025-06-15", "2025-06-16"]


def test_known_source_gap_covers_june_2025_outage() -> None:
    gap = downloader.known_gap_days()

    assert date(2025, 6, 15) in gap and date(2025, 7, 1) in gap
    assert date(2025, 6, 14) not in gap and date(2025, 7, 2) not in gap
