from ingestion.wikidata_leaders.visit_checks import finalize_visit_resolution


def _period(statement, valid_from, valid_to):
    return {"leader_qid": "Q37181", "statement_uri": statement, "valid_from": valid_from, "valid_to": valid_to}


# Lula: the first two terms share 2007-01-01, the third is separate.
PERIODS = [
    _period("first", "2003-01-01", "2007-01-01"),
    _period("second", "2007-01-01", "2011-01-01"),
    _period("third", "2023-01-01", None),
]


def _visit(statement, start_date):
    return {
        "leader_qid": "Q37181", "office_statement_uri": statement, "office_resolution_status": "resolved",
        "country_resolution_status": "resolved", "visitor_country_qid": "Q155", "host_country_qid": "Q77",
        "start_date": start_date, "end_date": start_date, "areas_visited_raw": "Montevideo",
        "wiki_page_id": 1, "wiki_revision_id": 2,
    }


def test_a_visit_under_a_separate_mandate_is_not_blocked_by_an_older_overlap():
    results, issues = finalize_visit_resolution([_visit("third", "2025-02-28")], PERIODS)

    assert results[0]["resolution_status"] == "resolved"
    assert issues == []


def test_a_visit_under_an_overlapping_mandate_still_needs_review():
    results, issues = finalize_visit_resolution([_visit("first", "2005-03-01")], PERIODS)

    assert results[0]["resolution_blockers"] == ["overlapping_office_periods"]
    assert issues[0]["code"] == "visit_resolution_blocked"
