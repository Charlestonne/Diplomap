from datetime import date
import io

import pytest

from ingestion.gdelt_events import spike_week


def test_iter_days_includes_both_endpoints_across_months() -> None:
    assert list(spike_week.iter_days(date(2024, 12, 31), date(2025, 1, 2))) == [
        date(2024, 12, 31),
        date(2025, 1, 1),
        date(2025, 1, 2),
    ]


def test_iter_days_rejects_reversed_range() -> None:
    with pytest.raises(ValueError, match="end_day must be on or after start_day"):
        list(spike_week.iter_days(date(2025, 1, 2), date(2025, 1, 1)))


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
        assert url == spike_week.MASTERFILELIST_URL
        assert timeout == 120
        return io.BytesIO(catalog)

    monkeypatch.setattr(spike_week.urllib.request, "urlopen", fake_urlopen)

    entries = spike_week.fetch_masterfilelist(date(2024, 12, 31), date(2025, 1, 1))

    assert [entry["timestamp_utc"] for entry in entries] == [
        "20241231000000",
        "20250101234500",
    ]
