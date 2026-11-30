# Airflow image for DiploMap: official image plus orchestration/requirements.txt,
# installed against the official Airflow constraints file.
FROM apache/airflow:3.3.2-python3.12

ARG AIRFLOW_VERSION=3.3.2
ARG PYTHON_VERSION=3.12

COPY requirements.txt /requirements.txt
RUN pip install --no-cache-dir "apache-airflow==${AIRFLOW_VERSION}" -r /requirements.txt \
    --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-${AIRFLOW_VERSION}/constraints-${PYTHON_VERSION}.txt"

# dbt has dependency ranges that conflict with the Airflow constraints: it lives in its own virtualenv so it can
# never upgrade a package Airflow depends on. Same duckdb version as Airflow's, so both write the same file format.
# PIP_USER=false: the official image sets PIP_USER=true, which pip refuses inside a virtualenv.
RUN python -m venv /home/airflow/dbt-venv \
    && PIP_USER=false /home/airflow/dbt-venv/bin/pip install --no-cache-dir "dbt-duckdb>=1.10,<2" \
        "duckdb==$(python -c 'import duckdb; print(duckdb.__version__)')"
ENV DBT_EXECUTABLE=/home/airflow/dbt-venv/bin/dbt

COPY --chmod=0755 scripts/start-scheduler.sh /opt/airflow/scripts/start-scheduler.sh
