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


def test_classify_article_sends_pairs_and_article_but_not_gold_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict = {}

    def fake_post(url: str, **kwargs) -> FakeResponse:
        sent["url"] = url
        sent["body"] = kwargs["json"]
        return FakeResponse(
            {
                "message": {
                    "content": (
                        '{"decisions":['
                        '{"gdelt_event_id":"1","decision":"keep","reason":"Bilateral talks."},'
                        '{"gdelt_event_id":"2","decision":"discard","reason":"Only fashion news."}'
                        ']}'
                    )
                }
            }
        )

    monkeypatch.setattr(pilot_llm.requests, "post", fake_post)

    article = pilot_llm.ArticleContext(
        source_url="https://example.test/one",
        title="Official talks",
        text="France and Germany held bilateral talks.",
        cases=[
            pilot_llm.ArticleCase(
                gdelt_event_id="1",
                event_date="2025-01-01",
                country_a="FRA",
                country_a_name="France",
                country_b="DEU",
                country_b_name="Germany",
            ),
            pilot_llm.ArticleCase(
                gdelt_event_id="2",
                event_date="2025-01-02",
                country_a="FRA",
                country_a_name="France",
                country_b="DEU",
                country_b_name="Germany",
            ),
        ],
    )
    result = pilot_llm.classify_article(
        base_url="http://localhost:11434",
        model="qwen3.5:4b",
        article=article,
    )

    prompt = sent["body"]["messages"][1]["content"]
    assert sent["url"] == "http://localhost:11434/api/chat"
    assert "France (FRA)" in prompt
    assert "Germany (DEU)" in prompt
    assert "France and Germany held bilateral talks." in prompt
    assert result["1"].decision == "keep"
    assert result["2"].decision == "discard"
    assert '"relevance":"relevant"' not in prompt
    assert '"relevance":"uncertain"' not in prompt
    assert sent["body"]["options"]["temperature"] == 0
    assert sent["body"]["options"]["num_ctx"] == 4096
    assert sent["body"]["options"]["num_predict"] == 192
    assert "between BOTH countries" in prompt
    assert "heads of state, official institutions, armed" in prompt
    assert "company story with no government/state role" in prompt
    assert "such as tariffs, sanctions, aid, threats" in prompt
    assert "US tariffs imposed on Canada or Mexico" in prompt
    assert "A summit where both governments participate also counts" in prompt
    assert "never discard because information is missing" in prompt


@pytest.mark.parametrize(
    "content",
    [
        "not JSON",
        '{"relevance":"maybe","reason":"Not a valid decision."}',
        '{"decisions":[{"gdelt_event_id":"1","decision":"maybe","reason":"Bad."}]}',
        '{"decisions":[{"gdelt_event_id":"1","decision":"discard","reason":""}]}',
        "[]",
    ],
)
def test_invalid_model_output_defaults_to_keep(content: str) -> None:
    result = pilot_llm._parse_classifications(content, ["1"])

    assert result["1"].decision == "keep"
    assert "safety" in result["1"].reason.lower()


def test_missing_batch_decision_defaults_to_keep() -> None:
    result = pilot_llm._parse_classifications(
        '{"decisions":[{"gdelt_event_id":"1","decision":"discard","reason":"Sports."}]}',
        ["1", "2"],
    )

    assert result["1"].decision == "discard"
    assert result["2"].decision == "keep"


@pytest.mark.parametrize(
    ("text", "expected_reason"),
    [
        ("Too short.", "too short"),
        ("Access denied. " + ("blocked response " * 30), "blocked or incomplete"),
    ],
)
def test_incomplete_article_content_is_kept_without_llm(
    text: str,
    expected_reason: str,
) -> None:
    reason = pilot_llm._article_content_issue(text)

    assert reason is not None
    assert expected_reason in reason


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
    classified_articles: list[pilot_llm.ArticleContext] = []

    def fake_fetch(url: str) -> ArticleFetchResult:
        fetched_urls.append(url)
        return ArticleFetchResult(
            requested_url=url,
            final_url=url,
            status="ok",
            title="Sample article",
            text="Sample article text. " * 30,
        )

    monkeypatch.setattr(pilot_llm, "fetch_article", fake_fetch)
    monkeypatch.setattr(pilot_llm, "check_model_available", lambda *_args: None)
    def fake_classify(**kwargs) -> dict[str, pilot_llm.Classification]:
        article = kwargs["article"]
        classified_articles.append(article)
        cases = article.cases
        return {
            case.gdelt_event_id: pilot_llm.Classification(
                "discard" if case.gdelt_event_id == "3" else "keep",
                "This is a test decision.",
            )
            for case in cases
        }

    monkeypatch.setattr(pilot_llm, "classify_article", fake_classify)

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
    assert [len(article.cases) for article in classified_articles] == [2, 1]
    assert len(predictions) == 3
    assert predictions[0]["predicted_action"] == "keep"
    assert predictions[0]["relevance"] == "relevant"
    assert predictions[0]["fetch_status"] == "ok"
    assert predictions[2]["predicted_action"] == "discard"
    assert predictions[0]["classification_source"] == "llm"
    assert len(predictions[0]) == len(set(predictions[0]))
