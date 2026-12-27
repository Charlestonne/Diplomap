# Article relevance pilot

The pilot runner fetches each distinct URL once, extracts the main article text,
and asks a local Ollama model to classify every URL/country-pair row. It sends
the article title and text with the country names, event date, and codes. Gold
annotations are never included in the model prompt. Article text is kept in
memory only; the output CSV contains predictions and fetch status, not article
text.

From the repository root, with Ollama running on the same machine and the model
already pulled:

```powershell
ollama pull qwen3.5:4b
.\.venv\Scripts\python.exe -m ingestion.article_relevance.pilot_llm
```

By default, the runner reads `pilot_sample_100.csv`, writes
`pilot_predictions.csv`, and uses `http://localhost:11434`. Override the model,
endpoint, input, or output with `--model`, `--ollama-url`, `--input`, and
`--output`.

Each unique URL is fetched only once per run, with a one-second delay between
URLs. The pilot contains 100 labeled URL/pair rows and 73 distinct URLs. Fetch
failures are assigned `uncertain`. The summary reports accuracy only on
`relevant` and `not_relevant` gold labels; manually labeled `uncertain` rows are
excluded from accuracy.
