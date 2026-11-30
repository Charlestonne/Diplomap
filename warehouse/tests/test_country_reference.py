from pathlib import Path

import duckdb
import pandas as pd
import pytest

from warehouse.dbt_build import render_model
from warehouse.staging.country_reference import (
    build_country_reference,
    load_country_reference,
)


ROOT = Path(__file__).resolve().parents[2]


def write_sources(tmp_path, cameo_rows, countrycode_rows):
    cameo_file = tmp_path / "CAMEO.country.txt"
    countrycode_file = tmp_path / "countrycode.csv"
    pd.DataFrame(cameo_rows).to_csv(cameo_file, sep="\t", index=False)
    pd.DataFrame(countrycode_rows).to_csv(countrycode_file, index=False)
    return cameo_file, countrycode_file


def test_country_reference_uses_cameo_name_and_countrycode_fips_and_continent(tmp_path):
    cameo_file, countrycode_file = write_sources(
        tmp_path,
        [{"CODE": "FRA", "LABEL": "French Republic"}],
        [{"ISO3": "FRA", "FIPS": "FR", "Continent": "Europe"}],
    )

    reference = build_country_reference(cameo_file, countrycode_file)

    assert reference.loc[0, ["country_name", "fips_code", "region"]].tolist() == [
        "French Republic",
        "FR",
        "Europe",
    ]


def test_country_reference_rejects_unmatched_cameo_code(tmp_path):
    cameo_file, countrycode_file = write_sources(
        tmp_path,
        [{"CODE": "ZZZ", "LABEL": "Unmapped"}],
        [{"ISO3": "FRA", "FIPS": "FR", "Continent": "Europe"}],
    )

    with pytest.raises(ValueError, match="no countrycode.csv match"):
        build_country_reference(cameo_file, countrycode_file)


def test_dimensions_use_reference_fips_without_wikidata_country_staging(tmp_path, monkeypatch):
    cameo_file, countrycode_file = write_sources(
        tmp_path,
        [{"CODE": "FRA", "LABEL": "French Republic"}],
        [{"ISO3": "FRA", "FIPS": "FR", "Continent": "Europe"}],
    )
    connection = duckdb.connect(":memory:")
    monkeypatch.chdir(tmp_path)
    try:
        load_country_reference(connection, cameo_file, countrycode_file)
        variables = {"cameo_eventcodes_file": str(ROOT / "DB/CAMEO.eventcodes.txt")}
        for model in ("dim_country", "dim_event_type"):
            connection.execute(f"CREATE TABLE {model} AS {render_model(model, variables)}")

        assert connection.execute(
            "SELECT country_name, iso3_code, fips_code, cameo_code, region FROM dim_country"
        ).fetchone() == ("French Republic", "FRA", "FR", "FRA", "Europe")
        assert connection.execute(
            "SELECT event_description FROM dim_event_type WHERE cameo_code = '042'"
        ).fetchone() == ("Make a visit",)
    finally:
        connection.close()
