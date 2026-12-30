"""Evaluate the local Ollama classifier against the manually labeled pilot CSV."""

from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ingestion.article_relevance.classifier import (
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    ArticleContext,
    Classification,
    check_model_available,
    classify_article,
    has_usable_article_text,
)
from ingestion.article_relevance.fetcher import ArticleFetchResult, fetch_article


DEFAULT_INPUT = Path(__file__).with_name("pilot_sample_100_simple.csv")
DEFAULT_OUTPUT = Path(__file__).with_name("pilot_predictions_simple.csv")
LABELS = {"keep", "discard"}
INPUT_COLUMNS = {"source_url", "relevance"}


def _read_pilot(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as pilot_file:
        reader = csv.DictReader(pilot_file)
        missing = INPUT_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Pilot CSV is missing required columns: {sorted(missing)}")
        rows = list(reader)

    if not rows:
        raise ValueError(f"Pilot CSV has no data rows: {path}")

    for line_number, row in enumerate(rows, start=2):
        if row["relevance"] not in LABELS:
            raise ValueError(
                f"Invalid keep/discard label on CSV line {line_number}: {row['relevance']!r}"
            )
        if not row["source_url"].strip():
            raise ValueError(f"CSV line {line_number} has no source URL.")
    labels_by_url: dict[str, set[str]] = {}
    for row in rows:
        labels_by_url.setdefault(row["source_url"], set()).add(row["relevance"])
    conflicts = [url for url, labels in labels_by_url.items() if len(labels) > 1]
    if conflicts:
        raise ValueError(
            f"Conflicting manual labels for the same URL: {conflicts[:5]}"
        )
    return rows


def _fetch_once_per_url(
    urls: list[str],
    *,
    delay_seconds: float,
) -> dict[str, ArticleFetchResult]:
    results: dict[str, ArticleFetchResult] = {}
    unique_urls = list(dict.fromkeys(urls))
    for index, url in enumerate(unique_urls, start=1):
        if index > 1 and delay_seconds:
            time.sleep(delay_seconds)
        result = fetch_article(url)
        results[url] = result
        print(f"Fetched {index}/{len(unique_urls)}: {result.status} {url}")
    return results


def _write_predictions(path: Path, rows: list[dict[str, str]]) -> None:
    prediction_columns = [
        "predicted_action",
        "classification_source",
        "fetch_status",
        "fetch_http_status",
        "final_url",
        "model",
    ]
    columns = [key for key in rows[0] if key not in prediction_columns]
    columns.extend(prediction_columns)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _print_summary(rows: list[dict[str, str]]) -> None:
    gold_discard = sum(row["relevance"] == "discard" for row in rows)
    predicted_discard = sum(row["predicted_action"] == "discard" for row in rows)
    correct_discard = sum(
        row["relevance"] == "discard" and row["predicted_action"] == "discard"
        for row in rows
    )
    false_discard = sum(
        row["relevance"] == "keep" and row["predicted_action"] == "discard"
        for row in rows
    )
    correct_action = sum(
        row["relevance"] == row["predicted_action"]
        for row in rows
    )
    model_rows = [
        row
        for row in rows
        if row["classification_source"] in {"llm", "url_only_llm"}
    ]
    model_correct = sum(
        row["relevance"] == row["predicted_action"]
        for row in model_rows
    )
    model_false_discard = sum(
        row["relevance"] == "keep" and row["predicted_action"] == "discard"
        for row in model_rows
    )
    fetch_failures = sum(row["fetch_status"] != "ok" for row in rows)
    incomplete_content_fallbacks = sum(
        row["classification_source"] == "url_only_llm"
        and row["fetch_status"] == "ok"
        for row in rows
    )

    print(f"Rows: {len(rows)}")
    print(f"Unique URLs classified by Ollama: {len(model_rows)}/{len(rows)}")
    print(f"Articles marked discard: {predicted_discard}/{len(rows)}")
    print(f"Gold discard articles correctly discarded: {correct_discard}/{gold_discard}")
    if predicted_discard:
        print(
            "Discard precision: "
            f"{correct_discard}/{predicted_discard} "
            f"({correct_discard / predicted_discard:.1%})"
        )
    if gold_discard:
        print(
            "Unrelated-article recall: "
            f"{correct_discard}/{gold_discard} ({correct_discard / gold_discard:.1%})"
        )
    print(f"Manually keep articles wrongly discarded: {false_discard}")
    print(
        f"Agreement with manual labels: {correct_action}/{len(rows)} "
        f"({correct_action / len(rows):.1%})"
    )
    if model_rows:
        print(
            f"Binary agreement on model-classified cases: {model_correct}/{len(model_rows)} "
            f"({model_correct / len(model_rows):.1%})"
        )
    print(f"Model false discards: {model_false_discard}")
    print(
        "URL-only fallback classifications: "
        f"{sum(row['classification_source'] == 'url_only_llm' for row in rows)}"
    )
    print(f"Article fetch failures: {fetch_failures}/{len(rows)}")
    print(
        "Incomplete-content URL-only fallbacks: "
        f"{incomplete_content_fallbacks}/{len(rows)}"
    )


def run_pilot(
    *,
    input_path: Path = DEFAULT_INPUT,
    output_path: Path = DEFAULT_OUTPUT,
    base_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_MODEL,
    fetch_delay_seconds: float = 1.0,
) -> int:
    rows = _read_pilot(input_path)
    rows_by_url: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        rows_by_url.setdefault(row["source_url"], []).append(row)

    check_model_available(base_url, model)

    fetches = _fetch_once_per_url(
        list(rows_by_url),
        delay_seconds=fetch_delay_seconds,
    )
    output_rows: list[dict[str, str]] = []
    for url, article_rows in rows_by_url.items():
        fetched = fetches[url]
        url_only = fetched.status != "ok" or not has_usable_article_text(fetched.text)
        if url_only:
            article = ArticleContext(source_url=url, title=None, text="")
            classification_source = "url_only_llm"
        else:
            article = ArticleContext(
                source_url=url,
                title=fetched.title,
                text=fetched.text or "",
            )
            classification_source = "llm"
        classification = classify_article(
            base_url=base_url,
            model=model,
            article=article,
        )

        output_rows.append(
            {
                "source_url": url,
                "relevance": article_rows[0]["relevance"],
                "event_count": str(len(article_rows)),
                "predicted_action": classification.decision,
                "classification_source": classification_source,
                "fetch_status": fetched.status,
                "fetch_http_status": str(fetched.http_status or ""),
                "final_url": fetched.final_url or "",
                "model": model,
            }
        )
        print(
            f"Classified URL {len(output_rows)}/{len(rows_by_url)}: "
            f"{classification.decision} ({classification_source})"
        )

    _write_predictions(output_path, output_rows)
    _print_summary(output_rows)
    print(f"Predictions written to {output_path}")
    return len(output_rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--fetch-delay", type=float, default=1.0)
    args = parser.parse_args()

    if args.fetch_delay < 0:
        parser.error("--fetch-delay must be non-negative")
    run_pilot(
        input_path=args.input,
        output_path=args.output,
        base_url=args.ollama_url,
        model=args.model,
        fetch_delay_seconds=args.fetch_delay,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
