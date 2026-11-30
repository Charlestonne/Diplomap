"""Helpers shared by the warehouse build: analysis configuration and production row counts.

The production tables themselves are built by dbt (dbt/, run by warehouse/dbt_build.py).
"""

from pathlib import Path

import yaml

DEFAULT_ANALYSIS_CONFIG = Path(__file__).resolve().parents[1] / "ingestion/config/analysis.yaml"


def read_analysis_config(config_path):
    values = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    if not isinstance(values, dict):
        raise ValueError("Analysis configuration must be a mapping")
    required = {"start_date", "end_date", "window_days"}
    if not required.issubset(values):
        raise ValueError(f"Analysis configuration must contain {sorted(required)}")
    window_days = int(values["window_days"])
    if window_days < 0:
        raise ValueError("window_days must be non-negative")
    return {
        "start_date": str(values["start_date"]),
        "end_date": str(values["end_date"]),
        "window_days": window_days,
    }


def production_summary(connection):
    table_names = (
        "dim_country", "dim_date", "dim_event_type",
        "dim_leader", "fact_visit", "fact_gdelt_event",
    )
    return {
        table_name: connection.execute(f"SELECT count(*) FROM {table_name}").fetchone()[0]
        for table_name in table_names
    }
