# Diplomap

Template by [Riccardo Tommasini](riccardotommasini.com/) from [INSA Lyon](https://www.insa-lyon.fr/).

![Insalogo](./images/logo-insa_0.png)

Students: CESBRON Charles, HABSIEGER Carl, MASSILA AKENDENGUE Daniel, PAGET Pierre-Louis

### Abstract

DiploMap is an interactive globe and diplomatic-network explorer that shows where world leaders travelled and how media coverage and bilateral interactions shift around those visits.

## Project Objectives

The project aims to:

- analyze where leaders travel and how often;
- compare media tone before and after diplomatic visits;
- measure changes in cooperation and conflict;
- identify the bilateral events and sources associated with a visit;
- represent travel relationships as a leader-country network.

## Getting Started (macOS and Windows)

### Prerequisites

| Tool           | Version                   | macOS                                                           | Windows                                                                              |
| -------------- | ------------------------- | --------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| Git            | any recent                | `xcode-select --install` or [git-scm.com](https://git-scm.com) | [git-scm.com](https://git-scm.com)                                                    |
| Docker Desktop | recent                    | [docker.com](https://www.docker.com/products/docker-desktop/)    | [docker.com](https://www.docker.com/products/docker-desktop/), with the WSL 2 backend |
| Node.js        | 20.19+ or 22.12+ (Vite 8) | [nodejs.org](https://nodejs.org) or `brew install node`        | [nodejs.org](https://nodejs.org)                                                      |
| Python         | 3.12+                     | [python.org](https://www.python.org) or `brew install python`  | [python.org](https://www.python.org) (tick "Add python.exe to PATH")                  |

On macOS the commands are `python3`; on Windows they are `python` (or `py`). The Windows commands below are for
PowerShell. Shell scripts keep LF line endings on Windows thanks to `.gitattributes`.

### 1. Local stack (Docker)

Airflow, Postgres, Neo4j, the backend and Jupyter run in Docker. A plain copy of `.env.example` holds fake
development values, enough to start the stack. The file must be named exactly `.env` (no trailing space), or Docker
Compose fails with `required variable POSTGRES_USER is missing a value`.

macOS:

```bash
cp .env.example .env
docker compose up -d --build --wait
```

Windows (PowerShell):

```powershell
Copy-Item .env.example .env
docker compose up -d --build --wait
```

On macOS, set `JUPYTER_UID` in `.env` to the output of `id -u` so Jupyter can save notebooks in
`business_questions/`. On Windows, keep the default `1000`.

| Service                | URL                        | Login                                                               |
| ---------------------- | -------------------------- | ------------------------------------------------------------------- |
| Airflow                | http://localhost:8081      | `AIRFLOW_ADMIN_USERNAME` / `AIRFLOW_ADMIN_PASSWORD` of `.env` |
| Neo4j Browser          | http://localhost:7474      | `neo4j` / `NEO4J_PASSWORD` of `.env`                          |
| Backend (FastAPI docs) | http://localhost:8000/docs | none                                                                |
| Jupyter                | http://localhost:8888      | `JUPYTER_TOKEN` of `.env`                                       |
| Frontend (DiploMap)    | http://localhost:3000      | none (calls the backend through `/api`)                             |

Stop the stack with `docker compose down` (add `-v` to also delete the volumes, data included).

On macOS (or any shell with `make`), the [`Makefile`](Makefile) wraps the usual commands: `make help` lists them
(`make up`, `make dags`, `make errors`, `make enable`, `make pipeline`, ...).

### 2. Run the data pipeline (Airflow)

The four DAGs are created **paused**. They are chained by Airflow assets, so only two of them are triggered by hand:

```text
1. diplomap_ingest_wikipedia  (manual)  ──► 2. diplomap_ingest_wikidata  (automatic, after Wikipedia)
                                                       │
3. diplomap_ingest_gdelt      (manual)  ───────────────┤
                                                       ▼
                                    4. diplomap_build_warehouse  (automatic, once GDELT AND Wikidata have run)
```

1. `diplomap_ingest_wikipedia` scrapes the leaders' trips from Wikipedia.
2. `diplomap_ingest_wikidata` starts by itself when Wikipedia finishes: it resolves the leaders and countries.
3. `diplomap_ingest_gdelt` downloads the daily GDELT exports and mentions between its `start_date` and `end_date`
   parameters and loads them into the raw tables of `/data/warehouse/landing.duckdb`. It does not depend on the two
   others and can run in parallel.
4. `diplomap_build_warehouse` starts by itself once both GDELT and Wikidata have produced new data: it builds the
   star schema, classifies eligible GDELT article URLs, builds the KPI views and Neo4j graph, then publishes
   `/data/warehouse/diplomap.duckdb`. It reads the raw GDELT tables in place from `landing.duckdb`, attached
   read-only, and does not copy them: the published warehouse holds only the staging, production and serving
   tables. A published warehouse from before `landing.duckdb` existed still holds the raw tables; the first build
   moves them to `landing.duckdb` once, so nothing has to be ingested again.

Before the warehouse build runs, Ollama must be running on the host with the configured model (default:
`qwen3.5:4b`). The Airflow scheduler runs in Docker and reaches the host through `host.docker.internal`; on Windows,
set `OLLAMA_HOST=0.0.0.0:11434` for the Ollama process and restart Ollama so Docker can reach it. Restrict inbound
port `11434` in Windows Firewall to the Docker network; do not expose the unauthenticated Ollama API to the public
internet. For two simultaneous classifications, configure `OLLAMA_NUM_PARALLEL=2` in the environment used to start
Ollama, then restart it. This setting is on the Ollama host, not in Airflow's `.env`; parallel contexts need
additional VRAM. Set `DIPLOMAP_OLLAMA_URL` and `DIPLOMAP_OLLAMA_MODEL` in `.env` to override the defaults.

The build judges the events that fall in a visit window (the KPIs only read those), whatever their number of sources.
Each event has up to three candidate articles (`event_article`): its `SOURCEURL`, then the articles of
`stg_gdelt_mention` that GDELT extracted the event from with the highest confidence (the oldest first among equals),
one per outlet (`DIPLOMAP_ARTICLE_MAX_PER_EVENT` changes the cap). They are tried in that order:
when a page gives no usable text (error, captcha, paywall), the next article is tried, and the first readable one
decides the event (`event_relevance`). Only when no page can be read is the event judged on its URLs, and then
discarded only when every article is. Each distinct URL is classified once. The fact table drops the events decided
`discard`; events without any article or outside every visit window are kept unclassified.
Decisions are checkpointed in `/data/warehouse/article_relevance_cache.duckdb` and copied into the published
warehouse as `article_relevance_cache`; completed classifications survive an interrupted build. Progress and cache
hit counts appear in the Airflow task logs. Fetching uses four workers, classification uses two, and pending URLs are
interleaved by hostname to spread requests across sites. Requests are rate-limited per host by
`DIPLOMAP_ARTICLE_FETCH_DELAY` (default one second). These worker counts can be changed with
`DIPLOMAP_ARTICLE_FETCH_WORKERS` and `DIPLOMAP_ARTICLE_CLASSIFY_WORKERS`. If Ollama is unreachable, the
classification task fails and the previous published warehouse remains in place.

So all four DAGs must be **unpaused** (the paused ones are never started by the assets), then Wikipedia and GDELT
triggered.

**From the Airflow UI** (http://localhost:8081): turn on the toggle of the four `diplomap_*` DAGs, then click
*Trigger* on `diplomap_ingest_wikipedia` and on `diplomap_ingest_gdelt` (the GDELT trigger form lets you set
`start_date` and `end_date`).

**From the terminal** (macOS):

```bash
make pipeline                                                    # full default range
make enable trigger-wikipedia
make trigger-gdelt GDELT_START_DATE=2024-12-17 GDELT_END_DATE=2025-01-15   # short range, see below
```

> **GDELT download time.** The default GDELT range (`2024-12-17` to `2025-03-14`, about 3 months) is long to
> download and load (about 90 daily exports, a lot of disk in the `data` volume). For a quick test, limit
> it to a few weeks, for example `GDELT_END_DATE=2025-01-15`. The warehouse is still built, only the visits
> covered by the downloaded days get KPIs.

> **Known GDELT outage.** GDELT published no export or mentions file from `2025-06-15` to `2025-07-01`
> (`2025-06-14` and `2025-07-02` are partial). These days are listed in `KNOWN_SOURCE_GAPS`
> (`ingestion/gdelt_events/downloader.py`): `diplomap_ingest_gdelt` logs them and still fails on any other day
> without a file. What it means for the KPIs: `warehouse/profiling/gdelt_measures.md`, *Source coverage gap*.

Follow the runs in the UI (*Grid* view of each DAG) or with `make dags` / `make errors`.

> **Full GDELT period.** To get KPIs for every visit (January to June 2025), run GDELT from `2024-12-17` to
> `2025-08-14` (15-day windows around the visits, plus 30 days of reporting delay): about 22,500 exports,
> 1.5 GB, around 3 hours. GDELT published nothing from 2025-06-14 18:00 to 2025-07-02 (source outage): the DAG
> logs a warning for those days and goes on.
>
> **Re-running GDELT alone does not rebuild the warehouse.** `diplomap_build_warehouse` waits for new GDELT
> **and** new Wikidata data. After a GDELT-only run, trigger it by hand (UI *Trigger*, or
> `docker compose exec airflow-scheduler airflow dags trigger diplomap_build_warehouse`).
>
> **Keep the machine awake (macOS).** If the Mac sleeps (idle sleep or closed lid), Docker freezes and Airflow kills
> the running task when it wakes up (`Too many failed heartbeats`). For long runs, stay on power with the lid open
> and run `caffeinate -dis` in a terminal. Never trigger a second GDELT run while one is loading: both write
> `landing.duckdb`, and the second fails with `Conflicting lock is held`.

#### Pitfalls when testing the frontend

1. **`DIPLOMAP_API_MODE` in an old `.env`.** `.env` files copied from an older `.env.example` still hold
   `DIPLOMAP_API_MODE=sample`, which overrides the `warehouse` default of `docker-compose.yml`: the app then shows the
   contract samples (4 example visits), not the pipeline data. Set `DIPLOMAP_API_MODE=warehouse` in `.env`, then
   `docker compose up -d backend`. Check with `docker compose exec backend env | grep DIPLOMAP_API_MODE`.
2. **No published warehouse yet.** In `warehouse` mode the API reads `/data/warehouse/diplomap.duckdb`, which
   only exists once `diplomap_build_warehouse` has succeeded in your own stack (the `data` volume is local, it is
   not shared through git). Until then every route answers **503** and the app shows the error. Run the pipeline
   above first (see the full-period and stay-awake notes).

### 3. Frontend (Globe and Network views) NOT TO BE REVIEWED FOR PART 2

In the Docker stack, http://localhost:3000 serves the built app; its nginx forwards `/api/*` to the backend, which
reads the warehouse published by `diplomap_build_warehouse` (`DIPLOMAP_API_MODE=warehouse`, the default; `sample`
answers the contract samples instead). Until the DAG has published a warehouse, the API answers 503: see the
pitfalls at the end of section 2.

The dev server runs on the mock responses (`frontend/src/mocks/`) unless `VITE_API_URL` is set. The backend serves
its routes at the root (`/leaders`, `/visits`, `/visits/{visit_key}/kpis`, `/network`, ...).

```bash
cd frontend
npm ci
npm run dev        # http://localhost:5173
npm test           # Vitest
npm run build      # type check and production build
```

To read the backend instead of the mocks:

- macOS: `VITE_API_URL=http://localhost:8000 npm run dev`
- Windows (PowerShell): `$env:VITE_API_URL="http://localhost:8000"; npm run dev`

### 4. Python tests

Create a virtual environment at the root of the repository.

macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r backend/requirements.txt httpx
python -m pytest            # or: make test
```

Windows (PowerShell):

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r backend/requirements.txt httpx
python -m pytest
```

If PowerShell refuses to run `Activate.ps1`, allow local scripts once with
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`. The Neo4j tests are skipped unless `NEO4J_PASSWORD` is set
and Neo4j is running.

## Database Creation (exploration script)

The project database is built by the Airflow pipeline (section 2 above). [`DB/createDB.py`](DB/createDB.py) is the
early exploration script; it downloads the latest GDELT export, stores
new events in a local DuckDB database, and loads the CAMEO event-code and
country reference tables. It also performs a few checks and summary queries on
the imported data.

Run it from the `DB` directory, with the virtual environment above activated, so that the local reference files
are found:

```bash
cd DB
python createDB.py
```

This script helped us become familiar with the structure of GDELT,
understand how its data is represented, and begin analyzing the
available events.

## Business Questions and SQL Queries

[`examples.sql`](examples.sql) contains the SQL queries corresponding to our
five business questions:

1. Where did each leader travel, and how often?
2. How did the media tone of bilateral GDELT events change before and after
   each visit?
3. How did the cooperative or conflictual character of bilateral events
   change?
4. Which bilateral events occurred around a visit, and which source URLs are
   attached?
5. How are leaders and countries connected through travel?

## KPI Views

The KPIs are served by two DuckDB views (contracts in [`table_contracts/`](table_contracts/)):
`v_visit_event` attributes the bilateral GDELT events to the 15 days before and the 15 days after each visit, and
`v_kpi_visit` computes, per visit, the event counts, the cooperative share, the tone and the Goldstein score before
and after, with their deltas and the low-volume and overlap flags. The `kpi_visit_day` pseudocode of
`examples.sql` is the first draft of this design.

## Repository Structure

```text
backend/            FastAPI backend (API contract, OpenAPI export, tests)
business_questions/ Analysis notebook
DB/                 Exploration script and reference data (CAMEO, countries)
frontend/           React frontend: Globe and Network views (Vite, Vitest)
ingestion/          GDELT, Wikidata and Wikipedia ingestion
orchestration/      Airflow image and DAGs
sample_datasets/    Sample rows and API example responses
table_contracts/    Table and view contracts (YAML) and modelling decisions
warehouse/          Staging, quality gate, star schema, views, Neo4j projection, tests
examples.sql        Business-question queries and KPI-table pseudocode
docker-compose.yml  Local stack
images/             Project images
```
