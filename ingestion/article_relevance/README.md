# Article relevance pilot

The pilot runner fetches each distinct URL once, extracts the main article text,
and asks a local Ollama model whether to `keep` or `discard` the article. The
model receives only the URL, title, and article text; it does not receive the
event date, country pair, event IDs, or manual annotations. The output contains
one prediction per unique URL, plus its manual label and fetch status. Article
text is kept in memory only.

Keep anything that concerns international relations, even indirectly:
diplomacy, governments, official institutions, heads of state, armed forces,
conflicts, security, sanctions, tariffs, trade, aid, migration, international
organizations, or cross-border political/economic events. Discard only articles
clearly unrelated to relations between countries, such as celebrity or artist
news, entertainment, fashion, sports results, purely local crime or arrests,
minor municipal news, local accidents or disasters, or company news with no
international or government dimension. If there is any meaningful
international-relations angle or the article is ambiguous, keep it.

When fetching fails, the model receives only the URL and may discard it only
when the URL makes an unrelated subject unmistakable; vague or ambiguous URLs
default to `keep`. Successfully fetched but incomplete or blocked article text
also switches to this URL-only classification. Malformed model responses
default to `keep`.

The downloader retries transient request failures and HTTP 408, 425, 429, and
5xx responses up to three times with a short exponential delay. Permanent
responses such as 403 and 404 are not retried; they are passed to the
conservative URL-only fallback instead. The downloader does not attempt to
bypass site access controls.

From the repository root, with Ollama running on the same machine and the model
already pulled:

```powershell
ollama pull qwen3.5:4b
.\.venv\Scripts\python.exe -m ingestion.article_relevance.pilot_llm
```

By default, the runner reads `ingestion/article_relevance/pilot_sample_100_simple.csv`,
writes `ingestion/article_relevance/pilot_predictions_simple.csv`, and uses
`http://localhost:11434`. Override the model, endpoint, input, or output with
`--model`, `--ollama-url`, `--input`, and `--output`.

Each unique URL is fetched only once per run, so the 100-row pilot with 73
distinct URLs requires at most 73 model calls. The runner waits one second
between URL fetches. Article text is capped at 4,000 characters and Ollama uses
a 4,096-token context. The summary compares predictions with the manual
`keep`/`discard` labels and reports URL-only fallback classifications
separately.

## Warehouse pipeline

The warehouse build uses the same classifier after GDELT staging and its
quality gate. Only distinct URLs belonging to events with `NumSources = 1` are
classified. Events with multiple sources and events without a usable URL are
kept. The fact table excludes an event only when its cached URL decision is
`discard`.

Before classification, the build scopes GDELT events to visitor-host country
pairs present in validated `fact_visit` data. Actor order may be either
direction; the scope is pair-based and does not restrict event dates to visit windows.
Events outside that pair scope are removed from the build's staged GDELT table,
but remain available in the raw GDELT staging data for a future rebuild.
Visits must start and end between 2024-12-17 and 2025-03-14. GDELT staging
covers 2024-12-02 through 2025-03-29 so the 15-day pre- and post-visit windows
are available.

The scheduler reads `DIPLOMAP_OLLAMA_URL` and `DIPLOMAP_OLLAMA_MODEL` from its
environment; defaults are `http://host.docker.internal:11434` and
`qwen3.5:4b`. The host's Ollama API must be reachable from Docker. If Ollama is
unavailable, the task fails before the new warehouse is published.

The warehouse classifier runs four bounded article-fetch workers and two
classification workers by default. Pending URLs are interleaved by hostname so
workers can make progress across different sites. Fetch requests are spaced per hostname by
`DIPLOMAP_ARTICLE_FETCH_DELAY` (one second by default), including redirects and
retries. Tune the worker counts with `DIPLOMAP_ARTICLE_FETCH_WORKERS` and
`DIPLOMAP_ARTICLE_CLASSIFY_WORKERS`. To allow two concurrent requests, set
`OLLAMA_NUM_PARALLEL=2` in the environment of the host Ollama process and
restart Ollama. This uses additional VRAM for the parallel context.

The persistent checkpoint database is
`/data/warehouse/article_relevance_cache.duckdb`. It stores one record per
URL, model, and prompt version: the `keep`/`discard` decision, whether it was
based on article text or URL alone, fetch status, final URL, and classification
timestamp. Article text is not stored. The build publishes the active cache
snapshot as `article_relevance_cache`. Airflow logs report eligible URL count,
cache hits, classification progress, fetch/LLM/cache timings, and final decision
totals.
