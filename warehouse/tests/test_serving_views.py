"""Tests for the serving views v_visit, v_visit_event and v_kpi_visit (warehouse/views/) on a hand-computed set.

Run from the repository root:

    pytest warehouse/tests/test_serving_views.py

Requires: duckdb, pytest, pyyaml.

France (1) visits Japan (2) twice, 2025-03-10..12 and 2025-03-20..21, so the POST window of visit 1
(03-13..03-27) overlaps both the visit days and the PRE window of visit 2 (03-05..03-19).
Visit 3 is a multilateral France -> Germany (3) visit. Visit 4 (France -> Italy, June) has no event.
Visit 5 is the return visit Japan -> France on 2025-04-15, with 10 conflict events before and 10 cooperative
events after: enough volume, and an overlap with visit 2 that only shows when the pair is read both ways.
"""

import sys
from pathlib import Path

import duckdb
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "warehouse" / "views"))
from build_views import build_views  # noqa: E402

SEED = """
INSERT INTO dim_country (country_key, country_name, iso3_code, fips_code, cameo_code, region) VALUES
    (1, 'France', 'FRA', 'FR', 'FRA', NULL), (2, 'Japan', 'JPN', 'JA', 'JPN', NULL),
    (3, 'Germany', 'DEU', 'GM', 'DEU', NULL), (4, 'Italy', 'ITA', 'IT', 'ITA', NULL);
INSERT INTO dim_event_type VALUES
    (1, '042', 'Make a visit', '04', 1, TRUE),
    (2, '190', 'Use conventional military force, not specified below', '19', 4, FALSE);
INSERT INTO dim_leader VALUES (1, 'Q1', 'Leader A', NULL, 1, DATE '2020-01-01', NULL),
                              (2, 'Q2', 'Leader B', NULL, 2, DATE '2020-01-01', NULL);
INSERT INTO dim_date
SELECT CAST(d AS DATE), year(d), month(d), week(d), day(d)
FROM generate_series(DATE '2024-12-17', DATE '2025-07-15', INTERVAL 1 DAY) AS t(d);
INSERT INTO fact_visit VALUES
    (1, 1, 1, 2, DATE '2025-03-10', DATE '2025-03-12', 3, FALSE, FALSE, FALSE, 1, 1,
     DATE '2025-02-23', DATE '2025-03-09', DATE '2025-03-13', DATE '2025-03-27'),
    (2, 1, 1, 2, DATE '2025-03-20', DATE '2025-03-21', 2, FALSE, FALSE, FALSE, 1, 1,
     DATE '2025-03-05', DATE '2025-03-19', DATE '2025-03-22', DATE '2025-04-05'),
    (3, 1, 1, 3, DATE '2025-05-10', DATE '2025-05-10', 1, TRUE, FALSE, FALSE, 1, 1,
     DATE '2025-04-25', DATE '2025-05-09', DATE '2025-05-11', DATE '2025-05-25'),
    (4, 1, 1, 4, DATE '2025-06-10', DATE '2025-06-10', 1, FALSE, FALSE, FALSE, 1, 1,
     DATE '2025-05-26', DATE '2025-06-09', DATE '2025-06-11', DATE '2025-06-25'),
    (5, 2, 2, 1, DATE '2025-04-15', DATE '2025-04-15', 1, FALSE, FALSE, FALSE, 1, 1,
     DATE '2025-03-31', DATE '2025-04-14', DATE '2025-04-16', DATE '2025-04-30');
INSERT INTO fact_gdelt_event VALUES
    (101, DATE '2025-02-23', 1, 2, 1, 'u101', 1.0, 2.0, 3, 1, 1.0),   -- first day of PRE of visit 1
    (102, DATE '2025-02-22', 1, 2, 1, 'u102', 1.0, 2.0, 3, 1, 1.0),   -- one day too early
    (103, DATE '2025-03-11', 2, 1, 2, 'u103', -5.0, -3.0, 2, 1, 1.0), -- during visit 1: no window (and PRE of visit 2)
    (104, DATE '2025-03-15', 2, 1, 1, 'u104', 1.0, 1.0, 2, 1, 1.0),   -- POST of 1 and PRE of 2, reversed pair
    (105, DATE '2025-03-27', 1, 2, 2, 'u105', -5.0, -1.0, 2, 1, 1.0), -- last day of POST of 1, POST of 2
    (106, DATE '2025-03-15', 1, 4, 1, 'u106', 1.0, 1.0, 2, 1, 1.0),   -- France-Italy: not the pair
    (107, DATE '2025-05-12', 3, 1, 1, 'u107', 1.0, 1.0, 2, 1, 1.0),   -- POST of multilateral visit 3
    (108, DATE '2025-05-12', 3, 4, 1, 'u108', 1.0, 1.0, 2, 1, 1.0);   -- Germany-Italy: another participant, not kept
-- Visit 5: two events a day, PRE 04-10..04-14 (conflict, Goldstein -5, tone -2),
--          POST 04-16..04-20 (cooperation, Goldstein 1, tone 3).
INSERT INTO fact_gdelt_event
SELECT 200 + i, DATE '2025-04-10' + ((i - 1) // 2)::INTEGER, 2, 1, 2, NULL, -5.0, -2.0, 2, 1, 1.0 FROM range(1, 11) AS t(i);
INSERT INTO fact_gdelt_event
SELECT 210 + i, DATE '2025-04-16' + ((i - 1) // 2)::INTEGER, 1, 2, 1, NULL, 1.0, 3.0, 2, 1, 1.0 FROM range(1, 11) AS t(i);
"""

# Computed by hand, visits 1 to 4: (visit_key, gdelt_event_id, window, day_offset)
EXPECTED = [
    (1, 101, "PRE", -15),
    (1, 104, "POST", 3),
    (1, 105, "POST", 15),
    (2, 103, "PRE", -9),
    (2, 104, "PRE", -5),
    (2, 105, "POST", 6),
    (3, 107, "POST", 2),
]


# Computed by hand from the events above:
#   visit 1  PRE {101}       POST {104, 105}
#   visit 2  PRE {103, 104}  POST {105}
#   visit 3  PRE {}          POST {107}
#   visit 4  no event
#   visit 5  PRE 10 x (conflict, -5, -2)  POST 10 x (cooperative, 1, 3); overlaps visit 2 (reversed pair)
# Columns: visit, n_pre, n_post, coop_pre, coop_post, d_coop, tone_pre, tone_post, d_tone,
#          goldstein_pre, goldstein_post, d_goldstein, is_low_volume, has_overlap
EXPECTED_KPI = [
    (1, 1, 2, 1.0, 0.5, -0.5, 2.0, 0.0, -2.0, 1.0, -2.0, -3.0, True, True),
    (2, 2, 1, 0.5, 0.0, -0.5, -1.0, -1.0, 0.0, -2.0, -5.0, -3.0, True, True),
    (3, 0, 1, None, 1.0, None, None, 1.0, None, None, 1.0, None, True, False),
    (4, 0, 0, None, None, None, None, None, None, None, None, None, True, False),
    (5, 10, 10, 0.0, 1.0, 1.0, -2.0, 3.0, 5.0, -5.0, 1.0, 6.0, False, True),
]


UNWEIGHTED_KPI = (
    "visit_key, n_events_pre, n_events_post, coop_share_pre, coop_share_post, delta_coop_share, "
    "tone_pre, tone_post, delta_tone, goldstein_pre, goldstein_post, delta_goldstein, is_low_volume, has_overlap"
)

# Weights set on top of SEED; values are unchanged. media_count = weight^2 keeps the fact consistent.
#   101: 2   103: 1   104: 3   105: 1   107: 2   visit 5: PRE 201..210 weigh 1..10, POST 211..220 weigh 1
WEIGHTS = """
UPDATE fact_gdelt_event SET weight = 2.0, media_count = 4 WHERE gdelt_event_id IN (101, 107);
UPDATE fact_gdelt_event SET weight = 3.0, media_count = 9 WHERE gdelt_event_id = 104;
UPDATE fact_gdelt_event SET weight = gdelt_event_id - 200, media_count = power(gdelt_event_id - 200, 2)
WHERE gdelt_event_id BETWEEN 201 AND 210;
"""

# Computed by hand, weighted mean = sum(weight * x) / sum(weight):
#   visit 1  PRE {101: w2 coop, tone 2, gold 1}
#            POST {104: w3 coop, tone 1, gold 1; 105: w1 conflict, tone -1, gold -5}
#            coop 3/4, tone (3 - 1)/4 = 0.5, gold (3 - 5)/4 = -0.5, n_eff 4^2 / (9 + 1) = 1.6
#   visit 2  PRE {103: w1 conflict, tone -3, gold -5; 104: w3}: coop 3/4, tone 0, gold -0.5, n_eff 1.6
#            POST {105}: coop 0, tone -1, gold -5
#   visit 3  POST {107}; visit 4 no event
#   visit 5  uniform values, so the means do not move; PRE n_eff 55^2 / 385, top 3 = (10 + 9 + 8) / 55
# Columns: visit, coop_w_pre, coop_w_post, d_coop_w, tone_w_pre, tone_w_post, d_tone_w,
#          goldstein_w_pre, goldstein_w_post, d_goldstein_w, n_eff_pre, n_eff_post, top3_pre, top3_post
EXPECTED_WEIGHTED_KPI = [
    (1, 1.0, 0.75, -0.25, 2.0, 0.5, -1.5, 1.0, -0.5, -1.5, 1.0, 1.6, 1.0, 1.0),
    (2, 0.75, 0.0, -0.75, 0.0, -1.0, -1.0, -0.5, -5.0, -4.5, 1.6, 1.0, 1.0, 1.0),
    (3, None, 1.0, None, None, 1.0, None, None, 1.0, None, None, 1.0, None, 1.0),
    (4, None, None, None, None, None, None, None, None, None, None, None, None, None),
    (5, 0.0, 1.0, 1.0, -2.0, 3.0, 5.0, -5.0, 1.0, 6.0, 55 ** 2 / 385, 10.0, 27 / 55, 0.3),
]


def build():
    connection = duckdb.connect()
    connection.execute((ROOT / "warehouse" / "dimensions_and_facts" / "schema.sql").read_text())
    connection.execute(SEED)
    build_views(connection)
    return connection


def test_attribution_matches_the_hand_computation():
    connection = build()
    rows = connection.execute(
        "SELECT visit_key, gdelt_event_id, visit_window, day_offset FROM v_visit_event WHERE visit_key <= 4 ORDER BY 1, 2"
    ).fetchall()
    assert rows == EXPECTED
    visit_5 = connection.execute(
        "SELECT visit_window, count(*), min(day_offset), max(day_offset) FROM v_visit_event "
        "WHERE visit_key = 5 GROUP BY 1 ORDER BY 1"
    ).fetchall()
    assert visit_5 == [("POST", 10, 1, 5), ("PRE", 10, -5, -1)]
    # One row per (visit, event).
    assert connection.execute(
        "SELECT count(*) = count(DISTINCT (visit_key, gdelt_event_id)) FROM v_visit_event"
    ).fetchone()[0]


def test_v_visit_resolves_every_visit_to_readable_values():
    connection = build()
    rows = connection.execute(
        "SELECT visit_key, leader_id, visitor_iso3, host_iso3, host_country_name, start_date::VARCHAR "
        "FROM v_visit ORDER BY visit_key"
    ).fetchall()
    assert rows == [
        (1, "Q1", "FRA", "JPN", "Japan", "2025-03-10"),
        (2, "Q1", "FRA", "JPN", "Japan", "2025-03-20"),
        (3, "Q1", "FRA", "DEU", "Germany", "2025-05-10"),
        (4, "Q1", "FRA", "ITA", "Italy", "2025-06-10"),
        (5, "Q2", "JPN", "FRA", "France", "2025-04-15"),
    ]
    # Every other column is copied from fact_visit unchanged.
    assert connection.execute(
        """
        SELECT count(*) FROM v_visit w JOIN fact_visit v USING (visit_key)
        WHERE (w.end_date, w.duration_days, w.is_multilateral IS NOT DISTINCT FROM v.is_multilateral, w.is_transit IS NOT DISTINCT FROM v.is_transit, w.matched_in_gdelt, w.pre_window_start,
               w.pre_window_end, w.post_window_start, w.post_window_end, w.wiki_page_id, w.wiki_revision_id)
            = (v.end_date_key, v.duration_days, TRUE, TRUE, v.matched_in_gdelt, v.pre_window_start,
               v.pre_window_end, v.post_window_start, v.post_window_end, v.wiki_page_id, v.wiki_revision_id)
        """
    ).fetchone()[0] == 5


def test_kpi_match_the_hand_computation():
    rows = build().execute(f"SELECT {UNWEIGHTED_KPI} FROM v_kpi_visit ORDER BY visit_key").fetchall()
    assert rows == EXPECTED_KPI


def test_weighted_kpi_match_the_hand_computation():
    connection = build()
    connection.execute(WEIGHTS)

    rows = connection.execute(
        """
        SELECT visit_key, coop_share_w_pre, coop_share_w_post, delta_coop_share_w,
               tone_w_pre, tone_w_post, delta_tone_w, goldstein_w_pre, goldstein_w_post, delta_goldstein_w,
               n_eff_pre, n_eff_post, top3_share_pre, top3_share_post
        FROM v_kpi_visit ORDER BY visit_key
        """
    ).fetchall()
    assert rows == [tuple(pytest.approx(v) if v is not None else None for v in row) for row in EXPECTED_WEIGHTED_KPI]
    # The unweighted columns do not depend on the weights.
    assert connection.execute(f"SELECT {UNWEIGHTED_KPI} FROM v_kpi_visit ORDER BY visit_key").fetchall() == EXPECTED_KPI


def test_equal_weights_give_the_unweighted_figures():
    rows = build().execute(
        """
        SELECT coop_share_w_pre IS NOT DISTINCT FROM coop_share_pre AND tone_w_post IS NOT DISTINCT FROM tone_post
               AND goldstein_w_pre IS NOT DISTINCT FROM goldstein_pre
               AND n_eff_pre IS NOT DISTINCT FROM nullif(n_events_pre, 0)::DOUBLE
        FROM v_kpi_visit
        """
    ).fetchall()
    assert rows == [(True,)] * 5


@pytest.mark.parametrize("view", ["v_visit", "v_visit_event", "v_kpi_visit"])
def test_view_matches_its_contract(view):
    """Names, order and types (a view reports every column as nullable, so nullability is not checked)."""
    actual = build().execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
        [view],
    ).fetchall()
    contract = yaml.safe_load((ROOT / "table_contracts" / f"{view}.yml").read_text())
    assert actual == [(c["name"], c["type"]) for c in contract["columns"]]


def test_source_gap_days_follow_the_known_outage():
    """Visit 4 (France -> Italy, 2025-06-10): its POST window 06-11..06-25 meets the 06-15..07-01 GDELT outage
    on 11 days; the PRE window 05-26..06-09 and every other visit are clear of it."""
    connection = build()
    assert connection.execute("SELECT first_day::VARCHAR, last_day::VARCHAR FROM ref_source_gap").fetchall() == [
        ("2025-06-15", "2025-07-01")
    ]
    rows = connection.execute(
        "SELECT visit_key, gap_days_pre, gap_days_post, has_source_gap FROM v_kpi_visit ORDER BY visit_key"
    ).fetchall()
    assert rows == [(1, 0, 0, False), (2, 0, 0, False), (3, 0, 0, False), (4, 0, 11, True), (5, 0, 0, False)]


def test_source_gap_days_sum_over_gaps_and_ignore_the_visit_days():
    connection = build()
    connection.execute(
        """
        DELETE FROM ref_source_gap;
        INSERT INTO ref_source_gap VALUES
            (DATE '2025-03-01', DATE '2025-03-02'),   -- 2 days in the PRE window of visit 1 (02-23..03-09)
            (DATE '2025-03-09', DATE '2025-03-14'),   -- 03-09 in PRE, 03-10..12 visit days (no window), 03-13..14 in POST
            (DATE '2025-01-01', DATE '2025-01-31');   -- meets no window
        """
    )
    rows = connection.execute(
        "SELECT gap_days_pre, gap_days_post, has_source_gap FROM v_kpi_visit WHERE visit_key = 1"
    ).fetchall()
    assert rows == [(3, 2, True)]
