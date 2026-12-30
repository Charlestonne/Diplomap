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
also switches to this URL-only classification: fewer than 250 characters, or
a marker of a bot check (captcha, "verify you are human", "unusual traffic"...)
or of a paywall ("subscribe to continue reading", "already a subscriber",
"réservé aux abonnés"...). Malformed model responses default to `keep`.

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
between URL fetches. Article text is capped at its first 1,000 characters (the lead) and Ollama uses
a 4,096-token context. The summary compares predictions with the manual
`keep`/`discard` labels and reports URL-only fallback classifications
separately.

## Warehouse pipeline

The warehouse build uses the same classifier once the production tables are
loaded (it needs `dim_country`, `fact_visit` and `stg_gdelt_mention`). Only the
events that fall in a visit window are judged, whatever their number of
sources: the visitor-host pair in either direction, dated in the PRE or POST
window, as in `v_visit_event`. Each event has up to three candidate articles,
listed in `event_article`: its `SOURCEURL` first, then the articles of
`stg_gdelt_mention` by decreasing `confidence` (GDELT's confidence that the
article describes the event, 10 to 100, the highest of its sentences), the
oldest first among equals, one per outlet.
`DIPLOMAP_ARTICLE_MAX_PER_EVENT` changes the cap.

The candidates are tried in rounds. Round 1 classifies the first article of
every event; round 2 the second article of the events whose first page gave no
usable text (fetch error, captcha, paywall, text too short), and so on. The
first article whose text could be read decides the event alone, and the
articles after it are not fetched. A URL shared by several events is
classified once, so a later build resumes from the cache: an article already
known as unreadable sends the event straight to the next one.

`event_relevance` holds one decision per event, with the number of articles
tried, how many of them could not be read, and the rank of the article that
decided. When no page could be read, the URL-only decisions of all the
articles apply: the event is discarded only when every article is.
The fact table excludes an event only when its event decision is `discard`;
events without any article and events outside every visit window are kept
unclassified.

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
