from __future__ import annotations

import csv
from pathlib import Path

import pytest

from ingestion.article_relevance import pilot_llm
from ingestion.article_relevance.fetcher import ArticleFetchResult


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise pilot_llm.requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self.payload


def test_check_model_available_requires_installed_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pilot_llm.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse(
            {"models": [{"name": "qwen3.5:4b"}]}
        ),
    )

    pilot_llm.check_model_available("http://localhost:11434/", "qwen3.5:4b")


def test_check_model_available_fails_when_model_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pilot_llm.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse({"models": []}),
    )

    with pytest.raises(pilot_llm.OllamaUnavailableError, match="not installed"):
        pilot_llm.check_model_available("http://localhost:11434", "qwen3.5:4b")


def test_classify_article_sends_pair_and_article_but_not_gold_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict = {}

    def fake_post(url: str, **kwargs) -> FakeResponse:
        sent["url"] = url
        sent["body"] = kwargs["json"]
        return FakeResponse(
            {
                "message": {
                    "content": '{"relevance":"relevant","reason":"The article describes bilateral talks."}'
                }
            }
        )

    monkeypatch.setattr(pilot_llm.requests, "post", fake_post)

    result = pilot_llm.classify_article(
        base_url="http://localhost:11434",
        model="qwen3.5:4b",
        country_a="FRA",
        country_a_name="France",
        country_b="DEU",
        country_b_name="Germany",
        event_date="2025-01-01",
        title="Official talks",
        text="France and Germany held bilateral talks.",
    )

    prompt = sent["body"]["messages"][1]["content"]
    assert sent["url"] == "http://localhost:11434/api/chat"
    assert "France (FRA)" in prompt
    assert "Germany (DEU)" in prompt
    assert "France and Germany held bilateral talks." in prompt
    assert "relevant" == result.relevance
    assert "gold_label" not in prompt
    assert sent["body"]["options"]["temperature"] == 0


@pytest.mark.parametrize(
    "content",
    [
        "not JSON",
        '{"relevance":"maybe","reason":"Not a valid label."}',
        '{"relevance":"relevant","reason":""}',
        "[]",
    ],
)
def test_invalid_model_output_becomes_uncertain(content: str) -> None:
    result = pilot_llm._parse_classification(content)

    assert result.relevance == "uncertain"


def test_run_pilot_fetches_each_url_once_and_writes_predictions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "pilot.csv"
    output_path = tmp_path / "predictions.csv"
    country_codes_path = tmp_path / "countrycode.csv"
    with country_codes_path.open("w", encoding="utf-8", newline="") as country_file:
        writer = csv.writer(country_file)
        writer.writerow(["Country Name", "ISO3"])
        writer.writerow(["France", "FRA"])
        writer.writerow(["Germany", "DEU"])

    rows = [
        {
            "gdelt_event_id": str(event_id),
            "event_date": "2025-01-01",
            "country_a": "FRA",
            "country_b": "DEU",
            "event_code": "042",
            "num_sources": "1",
            "num_articles": "2",
            "source_url": url,
            "relevance": label,
        }
        for event_id, url, label in [
            (1, "https://example.test/story", "relevant"),
            (2, "https://example.test/story", "uncertain"),
            (3, "https://example.test/other", "not_relevant"),
        ]
    ]
    with input_path.open("w", encoding="utf-8", newline="") as pilot_file:
        writer = csv.DictWriter(pilot_file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    fetched_urls: list[str] = []

    def fake_fetch(url: str) -> ArticleFetchResult:
        fetched_urls.append(url)
        return ArticleFetchResult(
            requested_url=url,
            final_url=url,
            status="ok",
            title="Sample article",
            text="Sample article text.",
        )

    monkeypatch.setattr(pilot_llm, "fetch_article", fake_fetch)
    monkeypatch.setattr(pilot_llm, "check_model_available", lambda *_args: None)
    monkeypatch.setattr(
        pilot_llm,
        "classify_article",
        lambda **_kwargs: pilot_llm.Classification(
            "relevant", "The story concerns both countries."
        ),
    )

    count = pilot_llm.run_pilot(
        input_path=input_path,
        output_path=output_path,
        country_codes_path=country_codes_path,
        fetch_delay_seconds=0,
    )

    with output_path.open(encoding="utf-8", newline="") as output_file:
        predictions = list(csv.DictReader(output_file))
    assert count == 3
    assert fetched_urls == [
        "https://example.test/story",
        "https://example.test/other",
    ]
    assert len(predictions) == 3
    assert predictions[0]["predicted_relevance"] == "relevant"
    assert predictions[0]["relevance"] == "relevant"
    assert predictions[0]["fetch_status"] == "ok"
