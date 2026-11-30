"""The GDELT fact path of warehouse/dbt_build.py: dbt candidate model -> quality gate -> dbt fact model.

An event with an unknown actor country must end in quality_quarantine (gdelt_11), not vanish in a join.
"""

import duckdb

from warehouse.dbt_build import render_model
from warehouse.quality_gate import quarantine


def test_unresolved_gdelt_event_is_quarantined_not_dropped():
    connection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE dim_date AS SELECT DATE '2025-01-10' AS date_key")
    connection.execute(
        "CREATE TABLE dim_country AS SELECT * FROM (VALUES (1, 'FRA'), (2, 'DEU')) AS t(country_key, cameo_code)"
    )
    connection.execute("CREATE TABLE dim_event_type AS SELECT 7 AS event_type_key, '042' AS cameo_code")
    connection.execute(
        """
        CREATE TABLE stg_gdelt_event AS SELECT * FROM (VALUES
            (1, DATE '2025-01-10', 'FRA', 'DEU', '042', 'http://a', 1.9, -1.5, 4),
            (2, DATE '2025-01-10', 'FRA', 'XXX', '042', 'http://b', 1.9, -1.5, 4)
        ) AS t(gdelt_event_id, event_date, actor1_country_code, actor2_country_code, event_code,
               source_url, goldstein_scale, avg_tone, num_mentions)
        """
    )

    connection.execute(f"CREATE TABLE stg_fact_gdelt AS {render_model('stg_fact_gdelt')}")
    quarantine.run(connection, ["stg_fact_gdelt"])
    connection.execute(f"CREATE TABLE fact_gdelt_event AS {render_model('fact_gdelt_event')}")

    assert connection.execute("SELECT gdelt_event_id FROM fact_gdelt_event").fetchall() == [(1,)]
    assert connection.execute(
        "SELECT rule_id, row_data->>'gdelt_event_id' FROM quality_quarantine"
    ).fetchall() == [("gdelt_11_country_dimension_missing", "2")]
