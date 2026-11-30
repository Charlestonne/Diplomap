import json

import duckdb

from warehouse.staging.loader import load_staging_collection


def write_collection(root, collection_id):
    collection = root / collection_id
    collection.mkdir()

    countries = [
        {
            "country_qid": "Q142",
            "country_name": "France",
            "iso3_code": "FRA",
            "fips_code": "FR",
            "reference_status": "checked",
        },
        {
            "country_qid": "Q30",
            "country_name": "United States",
            "iso3_code": "USA",
            "fips_code": "US",
            "reference_status": "checked",
        },
    ]
    office_statement_uri = "http://www.wikidata.org/entity/statement/Q3052772-office"
    office_periods = [
        {
            "statement_uri": office_statement_uri,
            "leader_local_id": "Q3052772$office",
            "leader_qid": "Q3052772",
            "leader_name": "Emmanuel Macron",
            "position_qid": "Q83307",
            "position_title": "President of France",
            "represented_country_iso3": "FRA",
            "valid_from": "2017-05-14",
            "valid_to": None,
            "end_date_status": "not_reported_open_interval",
        },
    ]
    visits = [
        {
            "resolution_status": "resolved",
            "office_resolution_status": "resolved",
            "country_resolution_status": "resolved",
            "resolution_blockers": [],
            "leader_qid": "Q3052772",
            "office_statement_uri": office_statement_uri,
            "visitor_country_qid": "Q142",
            "visitor_country_iso3": "FRA",
            "host_country_qid": "Q30",
            "host_country_iso3": "USA",
            "start_date": "2017-06-01",
            "end_date": "2017-06-01",
            "duration_days": 1,
            "is_multilateral": False,
            "is_transit": False,
            "wiki_language": "en",
            "wiki_page_id": 1,
            "wiki_revision_id": 1,
            "source_table_index": 1,
            "host_country_raw": "United States",
            "date_raw": "1 June 2017",
            "areas_visited_raw": None,
            "details_raw": None,
        },
    ]

    for filename, records in (
        ("countries.json", countries),
        ("office_periods.json", office_periods),
        ("visits.json", visits),
    ):
        (collection / filename).write_text(json.dumps(records), encoding="utf-8")
    (collection / "manifest.json").write_text(
        json.dumps({
            "stage": "entity_resolution_not_warehouse_loading",
            "status": "checked",
            "country_count": len(countries),
            "selected_office_periods": len(office_periods),
            "visit_count": len(visits),
        }),
        encoding="utf-8",
    )
    return collection


def test_loading_new_collection_replaces_the_active_wikidata_snapshot(tmp_path):
    database = tmp_path / "warehouse.duckdb"
    old_collection = write_collection(tmp_path, "20261129T141042959114Z")
    new_collection = write_collection(tmp_path, "20261130T152144680468Z")

    load_staging_collection(old_collection, database)
    with duckdb.connect(str(database)) as connection:
        connection.execute(
            """
            INSERT INTO stg_quarantine (
                collection_id, target_table, source_row_index, rejection_reason,
                source_file, source_record
            )
            VALUES
                ('old', 'stg_leader', 1, 'old_wikidata_issue', 'old.json', '{}'),
                ('old', 'stg_gdelt_event', 2, 'gdelt_issue', 'gdelt.csv', '{}')
            """
        )

    load_staging_collection(new_collection, database)

    with duckdb.connect(str(database)) as connection:
        for table in ("stg_country", "stg_leader", "stg_visit"):
            assert connection.execute(
                f"SELECT DISTINCT collection_id FROM {table}"
            ).fetchall() == [(new_collection.name,)]

        assert connection.execute(
            "SELECT target_table, collection_id FROM stg_quarantine"
        ).fetchall() == [("stg_gdelt_event", "old")]
