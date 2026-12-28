# Article relevance pilot

The pilot runner fetches each distinct URL once, extracts the main article text,
and asks a local Ollama model whether to `discard` or `keep` it for each
country-pair event. It sends the article title and text with the country names,
event dates, and IDs. Gold annotations are never included in the model prompt.
Article text is kept in memory only; the output CSV contains predictions and
fetch status, not article text.

This is a bilateral-relations filter: `keep` articles that substantively discuss
both countries' governments, heads of state, official institutions, armed
forces, or state-level political/economic relations. `discard` only clearly
unrelated subjects such as sports, entertainment, celebrities, private
individuals, local crime, or company stories without a government role. A
country appearing only as a nationality, club, person's name, place, or brand
does not establish a bilateral relationship. Missing, incomplete, or
ambiguous article text must be kept; even an LLM response that says it cannot
determine relevance is overridden to `keep`. Tariffs, sanctions, threats, aid,
ceasefires involving both countries, and summits attended by both governments
count as bilateral relations even if only one government's action is reported.

From the repository root, with Ollama running on the same machine and the model
already pulled:

```powershell
ollama pull qwen3.5:4b
.\.venv\Scripts\python.exe -m ingestion.article_relevance.pilot_llm
```

By default, the runner reads `pilot_sample_100.csv`, writes
`pilot_predictions_noise_filter.csv`, and uses `http://localhost:11434`.
Override the model, endpoint, input, or output with `--model`, `--ollama-url`,
`--input`, and `--output`.

Each unique URL is fetched only once per run, with a one-second delay between
URLs. The model handles one article per call but groups every country-pair case
for that URL, reducing this 100-row pilot to at most 73 calls without mixing
different articles in one prompt. Each article's text is capped at 4,000
characters. Ollama is configured with a 4,096-token context and a 192-token
response limit. Fetch failures, blocked/short extractions, and malformed or
incomplete model responses default to `keep`. The summary reports discard
precision, recall on manually annotated `not_relevant` cases, false discards,
and binary agreement.
