import json
from datetime import date
from unittest.mock import patch

import pytest

from ingestion.wikipedia_trips.config import load_analysis_period
from ingestion.wikipedia_trips.__main__ import main
from ingestion.wikipedia_trips.ingestion_pipeline import (
    extract_page_visits,
    normalize_and_filter_visit_dates,
    normalize_saved_visit_dates,
)
from ingestion.wikipedia_trips.inventory import load_inventory
from ingestion.wikipedia_trips.storage import save_raw_page


HTML = '''
<h2>2024</h2><table class="wikitable"><tr><td>Ignore</td></tr></table>
<h2>2025</h2><h3>Trips</h3>
<table class="wikitable">
<tr><th>Country</th><th>Areas visited</th><th>Date(s)</th><th>Details</th></tr>
<tr><td rowspan="2">Qatar [1]</td><td>Lusail</td><td>1 January</td><td>France and Argentina</td></tr>
<tr><td>Doha</td><td>14 March</td><td>Meeting</td></tr>
<tr><td>France</td><td>Paris</td><td>1 July</td><td>Outside scope</td></tr>
<tr><td>France</td><td>Paris</td><td>TBD</td><td>Unknown date</td></tr>
</table>
<h2>2026</h2><table class="wikitable"><tr><td>Ignore</td></tr></table>
'''


def test_analysis_period_matches_gdelt_and_includes_both_visit_start_boundaries():
    assert load_analysis_period() == (date(2024, 12, 17), date(2025, 3, 14))

    raw_visits = [
        {'year': 2024, 'date_raw': '16 December', 'host_country_raw': 'Italy'},
        {'year': 2024, 'date_raw': '17 December', 'host_country_raw': 'Italy'},
        {'year': 2025, 'date_raw': '14 March', 'host_country_raw': 'Italy'},
        {'year': 2025, 'date_raw': '15 March', 'host_country_raw': 'Italy'},
    ]
    visits, anomalies, excluded = normalize_and_filter_visit_dates(
        raw_visits, *load_analysis_period()
    )

    assert [visit['start_date'] for visit in visits] == ['2024-12-17', '2025-03-14']
    assert anomalies == []
    assert excluded == 2


def test_inventory_extracts_both_year_sections_for_the_analysis_period():
    required_years = {2024, 2025}
    sources = [
        source
        for leader in load_inventory()
        for source in leader['trips_pages']
    ]

    assert sources
    assert all(required_years.issubset(source['years']) for source in sources)


def test_parser_handles_subsections_and_country_rowspans():
    visits = extract_page_visits({'text': HTML, 'pageid': 10, 'revid': 20}, 'Leader', 2025)
    assert len(visits) == 4
    assert [visit['host_country_raw'] for visit in visits[:2]] == ['Qatar [1]', 'Qatar [1]']
    assert visits[0]['details_raw'] == 'France and Argentina'
    assert visits[1]['source_row_index'] == 2


def test_parser_accepts_dates_alias_and_ignores_technical_columns():
    html = '''
    <h2>2025</h2>
    <table class="wikitable">
      <tr><th>Unnamed: 0</th><th>Country</th><th>Areas visited</th><th>Dates</th><th>Details</th><th>Image</th></tr>
      <tr><td></td><td>Italy</td><td>Rome</td><td>9 January</td><td>Meeting</td><td></td></tr>
    </table>
    '''
    visits = extract_page_visits({'text': html, 'pageid': 10, 'revid': 20}, 'Leader', 2025)
    assert len(visits) == 1
    assert visits[0]['host_country_raw'] == 'Italy'
    assert visits[0]['date_raw'] == '9 January'


def test_parser_skips_unrelated_tables_in_year_section():
    html = '''
    <h2>2025</h2>
    <table class="wikitable"><tr><th>Topic</th><th>Value</th></tr><tr><td>Note</td><td>x</td></tr></table>
    <table class="wikitable">
      <tr><th>Country</th><th>Areas visited</th><th>Date(s)</th><th>Details</th></tr>
      <tr><td>Italy</td><td>Rome</td><td>9 January</td><td>Meeting</td></tr>
    </table>
    '''
    visits = extract_page_visits({'text': html, 'pageid': 10, 'revid': 20}, 'Leader', 2025)
    assert len(visits) == 1
    assert visits[0]['host_country_raw'] == 'Italy'


def test_page_without_trip_table_returns_empty_visits():
    html = '''
    <h2>2025</h2>
    <table class="wikitable"><tr><th>Topic</th><th>Value</th></tr><tr><td>Note</td><td>x</td></tr></table>
    '''
    visits = extract_page_visits({'text': html, 'pageid': 10, 'revid': 20}, 'Leader', 2025)
    assert visits == []


def test_page_without_trip_table_is_saved_as_anomaly(tmp_path):
    capture = save_raw_page(
        'leader',
        {'title': 'Trips', 'language': 'en', 'years': [2025]},
        {
            'text': '<h2>2025</h2><table class="wikitable">'
                    '<tr><th>Topic</th><th>Value</th></tr>'
                    '<tr><td>Note</td><td>x</td></tr></table>',
            'pageid': 10,
            'revid': 20,
        },
        tmp_path / 'raw',
    )
    analysis_config = tmp_path / 'analysis.yaml'
    analysis_config.write_text(
        'start_date: "2024-12-17"\nend_date: "2025-03-14"\n',
        encoding='utf-8',
    )

    summary = normalize_saved_visit_dates(
        capture,
        'Leader',
        2025,
        output=tmp_path / 'normalized',
        analysis_config=analysis_config,
    )

    assert summary['extracted'] == 0
    assert summary['normalized'] == 0
    assert summary['anomalies'] == 1
    anomalies = json.loads((summary['output'] / 'anomalies.json').read_text())
    assert anomalies[0]['error_code'] == 'no_compatible_trip_table'
    assert json.loads((summary['output'] / 'visits.json').read_text()) == []
    # The reason is explicit and stops the pipeline: the headers found are named.
    assert summary['warnings'] == []
    assert len(summary['issues']) == 1 and "['Topic', 'Value']" in summary['issues'][0]


def _summary_for(tmp_path, text, year=2025):
    capture = save_raw_page(
        'leader', {'title': 'Trips', 'language': 'en', 'years': [year]},
        {'text': text, 'pageid': 10, 'revid': 20}, tmp_path / 'raw',
    )
    analysis_config = tmp_path / 'analysis.yaml'
    analysis_config.write_text('start_date: "2024-12-17"\nend_date: "2025-03-14"\n', encoding='utf-8')
    return normalize_saved_visit_dates(capture, 'Leader', year, output=tmp_path / 'normalized',
                                       analysis_config=analysis_config)


def _trip_table(dates):
    rows = ''.join(f'<tr><td>France</td><td>Paris</td><td>{value}</td><td>Visit</td></tr>' for value in dates)
    return ('<table class="wikitable"><tr><th>Country</th><th>Areas visited</th><th>Date(s)</th>'
            f'<th>Details</th></tr>{rows}</table>')


def test_a_missing_year_section_is_a_warning_not_an_issue(tmp_path):
    summary = _summary_for(tmp_path, '<h2>2025</h2>' + _trip_table(['9 January']), year=2024)

    assert summary['issues'] == []
    assert len(summary['warnings']) == 1 and "No '2024' heading" in summary['warnings'][0]
    anomalies = json.loads((summary['output'] / 'anomalies.json').read_text())
    assert anomalies[0]['error_code'] == 'year_section_missing'


def test_many_unreadable_dates_stop_the_pipeline(tmp_path):
    summary = _summary_for(tmp_path, '<h2>2025</h2>' + _trip_table(['9 January', 'Jan the 9th', 'soon']))

    assert len(summary['issues']) == 1 and "2 of 3 date cells" in summary['issues'][0]


def test_a_few_unreadable_dates_are_only_reported(tmp_path):
    dates = ['9 January', '10 January', '11 January', '12 January', '13 January', 'TBD']
    summary = _summary_for(tmp_path, '<h2>2025</h2>' + _trip_table(dates))

    assert summary['issues'] == []
    assert len(summary['warnings']) == 1 and "1 of 6 date cells" in summary['warnings'][0]


def test_cli_saved_html_through_qid_cache_and_output_files(tmp_path, monkeypatch, capsys):
    capture = save_raw_page(
        'macron',
        {'title': 'List of international presidential trips made by Emmanuel Macron',
         'language': 'en', 'years': [2025]},
                            {'text': HTML, 'pageid': 10, 'revid': 20}, tmp_path / 'raw')
    # Keep this integration test independent from the production inventory.
    # The saved capture identifies its leader as ``macron``, so the fixture
    # inventory must contain the same local identifier and page title.
    inventory = tmp_path / 'leaders.yaml'
    inventory.write_text(
        """
- leader_id: macron
  leader_name: Emmanuel Macron
  leader_page: Emmanuel Macron
  leader_language: en
  represented_country_iso3: FRA
  represented_country_qid: Q142
  position_qids: [Q191954]
  trips_pages:
    - title: Trips
      language: en
      years: [2025]
""",
        encoding='utf-8',
    )
    cache_path = tmp_path / 'cache.json'
    cache_path.write_text(json.dumps({'en': {
        'Qatar': {'qid': 'Q846', 'resolved_title': 'Qatar', 'status': 'resolved'},
        'Emmanuel Macron': {'qid': 'Q3052772', 'resolved_title': 'Emmanuel Macron', 'status': 'resolved'},
    }}))
    config = tmp_path / 'analysis.yaml'
    config.write_text('start_date: "2024-12-17"\nend_date: "2025-03-14"\n')
    output = tmp_path / 'output'
    monkeypatch.setattr('sys.argv', ['wikipedia_trips', '--normalize', '--saved-page', str(capture),
                                    '--leader', 'Emmanuel Macron', '--inventory', str(inventory),
                                    '--resolve-qids', '--qid-cache', str(cache_path),
                                    '--analysis-config', str(config), '--normalized-output', str(output)])
    with patch('ingestion.wikipedia_trips.qid_resolver.fetch_page_qids', side_effect=AssertionError('Unexpected network request')):
        main()
    files = list(output.rglob('visits.json'))
    assert len(files) == 1
    visits = json.loads(files[0].read_text())
    anomalies = json.loads(files[0].with_name('anomalies.json').read_text())
    assert len(visits) == 2
    assert visits[1]['end_date'] == '2025-03-14'
    assert all(visit['host_country_qid'] == 'Q846' for visit in visits)
    assert visits[0]['host_country_raw'] == 'Qatar [1]'
    assert visits[0]['host_country_name'] == 'Qatar'
    assert len(anomalies) == 1 and anomalies[0]['date_raw'] == 'TBD'
    assert anomalies[0]['error_code'] == 'invalid_visit_date'
    assert 'outside scope: 1' in capsys.readouterr().out


@pytest.mark.parametrize('arguments', [
    ['--resolve-qids'], ['--refresh-qids'], ['--normalize'],
    ['--collect', '--normalize', '--saved-page', 'unused'],
])
def test_cli_rejects_incompatible_options(arguments, monkeypatch):
    monkeypatch.setattr('sys.argv', ['wikipedia_trips', *arguments])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


def test_source_coordinates_are_unique_across_the_years_of_a_page():
    table = ('<table class="wikitable"><tr><th>Country</th><th>Date(s)</th></tr>'
             '<tr><td>France</td><td>9 January</td></tr></table>')
    page = {'text': f'<h2>2024</h2>{table}<h2>2025</h2>{table}', 'pageid': 10, 'revid': 20}

    coordinates = {
        (visit['source_table_index'], visit['source_row_index'])
        for year in (2024, 2025)
        for visit in extract_page_visits(page, 'Leader', year)
    }

    assert coordinates == {(1, 1), (2, 1)}
