SHELL := /bin/sh

COMPOSE := docker compose
AIRFLOW_EXEC := $(COMPOSE) exec -T airflow-scheduler airflow
PYTHON ?= .venv/bin/python
GDELT_START_DATE ?= 2024-12-17
GDELT_END_DATE ?= 2025-03-14

.PHONY: help up down status health dags errors compile test dbt-parse dbt-build enable trigger-wikipedia trigger-gdelt pipeline

help:
	@printf '%s\n' \
		'make up                  Start the Docker stack' \
		'make status              Show container status' \
		'make health              Check Airflow health' \
		'make dags                List Airflow DAGs' \
		'make errors              Show DAG import errors' \
		'make compile             Check Python syntax' \
		'make test                Run the Python test suite' \
		'make dbt-parse           Validate the dbt project' \
		'make dbt-build           Build DuckDB production models with dbt' \
		'make enable              Unpause all project DAGs' \
		'make trigger-wikipedia   Trigger the Wikipedia DAG' \
		'make trigger-gdelt       Trigger the GDELT DAG (GDELT_START_DATE, GDELT_END_DATE)' \
		'make pipeline            Start the stack and trigger ingestion'

up:
	$(COMPOSE) up -d --build --wait

down:
	$(COMPOSE) down

status:
	$(COMPOSE) ps

health:
	curl --fail --silent --show-error http://localhost:8081/api/v2/monitor/health
	@printf '\n'

dags:
	$(AIRFLOW_EXEC) dags list

errors:
	$(AIRFLOW_EXEC) dags list-import-errors

compile:
	$(PYTHON) -m py_compile ingestion/common/*.py ingestion/gdelt_events/*.py ingestion/wikipedia_trips/*.py ingestion/wikidata_leaders/*.py orchestration/dags/*.py

test:
	$(PYTHON) -m pytest

DBT ?= .venv/bin/dbt
DBT_DATABASE ?= data/warehouse/warehouse_build.duckdb

dbt-parse:
	$(DBT) parse --project-dir dbt --profiles-dir dbt --target warehouse \
		--target-path /tmp/diplomap-dbt-parse-target --log-path /tmp/diplomap-dbt-logs

dbt-build:
	DBT_DUCKDB_PATH=$(DBT_DATABASE) $(DBT) build --project-dir dbt --profiles-dir dbt --target warehouse \
		--target-path /tmp/diplomap-dbt-target \
		--log-path /tmp/diplomap-dbt-logs \
		--vars '{"analysis_start_date":"2025-01-01","analysis_end_date":"2025-06-30","analysis_window_days":15,"cameo_eventcodes_file":"DB/CAMEO.eventcodes.txt"}'

enable:
	$(AIRFLOW_EXEC) dags unpause diplomap_ingest_wikipedia
	$(AIRFLOW_EXEC) dags unpause diplomap_ingest_wikidata
	$(AIRFLOW_EXEC) dags unpause diplomap_ingest_gdelt
	$(AIRFLOW_EXEC) dags unpause diplomap_build_warehouse

trigger-wikipedia:
	$(AIRFLOW_EXEC) dags unpause diplomap_ingest_wikipedia
	$(AIRFLOW_EXEC) dags trigger diplomap_ingest_wikipedia

trigger-gdelt:
	$(AIRFLOW_EXEC) dags unpause diplomap_ingest_gdelt
	$(AIRFLOW_EXEC) dags trigger diplomap_ingest_gdelt --conf '{"start_date":"$(GDELT_START_DATE)","end_date":"$(GDELT_END_DATE)"}'

pipeline: up
	$(MAKE) enable
	$(MAKE) trigger-wikipedia
	$(MAKE) trigger-gdelt
	@echo 'Wikipedia and GDELT triggered; asset dependencies will trigger Wikidata and the warehouse.'
