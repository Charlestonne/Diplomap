from __future__ import annotations

import csv
from pathlib import Path

import pytest

from ingestion.article_relevance import classifier
from ingestion.article_relevance import pilot_llm
from ingestion.article_relevance.fetcher import ArticleFetchResult


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise classifier.requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self.payload


def test_check_model_available_requires_installed_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        classifier.requests,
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
        classifier.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse({"models": []}),
    )

    with pytest.raises(classifier.OllamaUnavailableError, match="not installed"):
        pilot_llm.check_model_available("http://localhost:11434", "qwen3.5:4b")


def test_classify_article_sends_only_url_title_and_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict = {}

    def fake_post(url: str, **kwargs) -> FakeResponse:
        sent["url"] = url
        sent["body"] = kwargs["json"]
        return FakeResponse({"message": {"content": '{"decision":"keep"}'}})

    monkeypatch.setattr(classifier.requests, "post", fake_post)
    result = pilot_llm.classify_article(
        base_url="http://localhost:11434/",
        model="qwen3.5:4b",
        article=pilot_llm.ArticleContext(
            source_url="https://example.test/story",
            title="Official talks",
            text="France and Germany held bilateral talks.",
        ),
    )

    messages = sent["body"]["messages"]
    prompt = messages[1]["content"]
    assert sent["url"] == "http://localhost:11434/api/chat"
    assert result == pilot_llm.Classification("keep")
    assert "https://example.test/story" in prompt
    assert "Official talks" in prompt
    assert "France and Germany held bilateral talks." in prompt
    assert len(messages) == 2
    assert sent["body"]["options"]["temperature"] == 0
    assert sent["body"]["options"]["num_ctx"] == 4096


def test_classify_article_sends_only_the_lead_of_a_long_article(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict = {}

    def fake_post(url: str, **kwargs) -> FakeResponse:
        sent["prompt"] = kwargs["json"]["messages"][1]["content"]
        return FakeResponse({"message": {"content": '{"decision":"keep"}'}})

    monkeypatch.setattr(classifier.requests, "post", fake_post)
    lead = "L" * classifier.ARTICLE_TEXT_LIMIT
    pilot_llm.classify_article(
        base_url="http://localhost:11434",
        model="qwen3.5:4b",
        article=pilot_llm.ArticleContext(
            source_url="https://example.test/story",
            title="Official talks",
            text=lead + "REST OF THE ARTICLE",
        ),
    )

    assert lead in sent["prompt"]
    assert "REST OF THE ARTICLE" not in sent["prompt"]
    assert "[Article text truncated]" in sent["prompt"]


def test_classification_without_article_text_uses_a_conservative_url_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict = {}

    def fake_post(_url: str, **kwargs) -> FakeResponse:
        sent["messages"] = kwargs["json"]["messages"]
        return FakeResponse({"message": {"content": '{"decision":"keep"}'}})

    monkeypatch.setattr(classifier.requests, "post", fake_post)
    result = pilot_llm.classify_article(
        base_url="http://localhost:11434",
        model="qwen3.5:4b",
        article=pilot_llm.ArticleContext(
            source_url="https://example.test/unclear-story",
            title=None,
            text="",
        ),
    )

    system_prompt, user_prompt = [message["content"] for message in sent["messages"]]
    assert result == pilot_llm.Classification("keep")
    assert "use only what is explicit in the URL" in system_prompt
    assert "if it is vague or ambiguous, KEEP it" in system_prompt
    assert user_prompt == "URL: https://example.test/unclear-story"


@pytest.mark.parametrize(
    "content",
    ["not JSON", '{"decision":"maybe"}', "[]"],
)
def test_invalid_model_output_defaults_to_keep(content: str) -> None:
    assert classifier._parse_decision(content) == classifier.Classification("keep")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Too short.", False),
        ("Access denied. " + ("blocked response " * 30), False),
        ("Article text. " * 30, True),
    ],
)
def test_article_text_usability(
    text: str,
    expected: bool,
) -> None:
    assert pilot_llm.has_usable_article_text(text) is expected


def test_run_pilot_classifies_each_url_once_and_writes_one_row_per_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "pilot.csv"
    output_path = tmp_path / "predictions.csv"
    rows = [
        {"source_url": url, "relevance": label}
        for url, label in [
            ("https://example.test/story", "keep"),
            ("https://example.test/story", "keep"),
            ("https://example.test/other", "discard"),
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

    def fake_classify(**kwargs) -> pilot_llm.Classification:
        article = kwargs["article"]
        classified_articles.append(article)
        return pilot_llm.Classification(
            "discard" if article.source_url.endswith("other") else "keep"
        )

    monkeypatch.setattr(pilot_llm, "fetch_article", fake_fetch)
    monkeypatch.setattr(pilot_llm, "check_model_available", lambda *_args: None)
    monkeypatch.setattr(pilot_llm, "classify_article", fake_classify)

    count = pilot_llm.run_pilot(
        input_path=input_path,
        output_path=output_path,
        fetch_delay_seconds=0,
    )

    with output_path.open(encoding="utf-8", newline="") as output_file:
        predictions = list(csv.DictReader(output_file))
    assert count == 2
    assert fetched_urls == [
        "https://example.test/story",
        "https://example.test/other",
    ]
    assert [article.source_url for article in classified_articles] == fetched_urls
    assert len(predictions) == 2
    assert predictions[0]["predicted_action"] == "keep"
    assert predictions[0]["relevance"] == "keep"
    assert predictions[0]["event_count"] == "2"
    assert predictions[1]["predicted_action"] == "discard"
    assert "gdelt_event_id" not in predictions[0]


def test_run_pilot_uses_url_only_llm_after_fetch_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "pilot.csv"
    output_path = tmp_path / "predictions.csv"
    input_path.write_text(
        "source_url,relevance\nhttps://example.test/story,keep\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        pilot_llm,
        "fetch_article",
        lambda url: ArticleFetchResult(
            requested_url=url,
            final_url=None,
            status="http_error",
            title=None,
            text="",
            http_status=403,
        ),
    )
    monkeypatch.setattr(pilot_llm, "check_model_available", lambda *_args: None)
    classify_calls: list[dict] = []

    def fake_classify(**kwargs) -> pilot_llm.Classification:
        classify_calls.append(kwargs)
        return pilot_llm.Classification("keep")

    monkeypatch.setattr(pilot_llm, "classify_article", fake_classify)

    pilot_llm.run_pilot(
        input_path=input_path,
        output_path=output_path,
        fetch_delay_seconds=0,
    )

    with output_path.open(encoding="utf-8", newline="") as output_file:
        prediction = next(csv.DictReader(output_file))
    assert prediction["predicted_action"] == "keep"
    assert prediction["classification_source"] == "url_only_llm"
    assert classify_calls[0]["article"].title is None
    assert classify_calls[0]["article"].text == ""


def test_run_pilot_uses_url_only_llm_for_incomplete_article_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "pilot.csv"
    output_path = tmp_path / "predictions.csv"
    input_path.write_text(
        "source_url,relevance\nhttps://example.test/story,keep\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        pilot_llm,
        "fetch_article",
        lambda url: ArticleFetchResult(
            requested_url=url,
            final_url=url,
            status="ok",
            title="Story",
            text="Too short to classify.",
        ),
    )
    monkeypatch.setattr(pilot_llm, "check_model_available", lambda *_args: None)
    classify_calls: list[dict] = []

    def fake_classify(**kwargs) -> pilot_llm.Classification:
        classify_calls.append(kwargs)
        return pilot_llm.Classification("keep")

    monkeypatch.setattr(pilot_llm, "classify_article", fake_classify)

    pilot_llm.run_pilot(
        input_path=input_path,
        output_path=output_path,
        fetch_delay_seconds=0,
    )

    with output_path.open(encoding="utf-8", newline="") as output_file:
        prediction = next(csv.DictReader(output_file))
    assert prediction["classification_source"] == "url_only_llm"
    assert classify_calls[0]["article"].title is None
    assert classify_calls[0]["article"].text == ""
