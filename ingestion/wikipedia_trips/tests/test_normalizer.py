from datetime import date

import pytest

from ingestion.wikipedia_trips.normalizer import normalize_visit, parse_visit_dates


@pytest.mark.parametrize('text,start,end', [
    ('9 January', '2025-01-09', '2025-01-09'),
    ('27–28 February', '2025-02-27', '2025-02-28'),
    ('31 March—2 April', '2025-03-31', '2025-04-02'),
    ('12 - 14 March [ 1 ]', '2025-03-12', '2025-03-14'),
    (' 9\u00a0January [2] ', '2025-01-09', '2025-01-09'),
    # Month first (American pages).
    ('April 26', '2025-04-26', '2025-04-26'),
    ('April 25–26', '2025-04-25', '2025-04-26'),
    ('March 31–April 2', '2025-03-31', '2025-04-02'),
    # Year written in the cell.
    ('14 February 2025', '2025-02-14', '2025-02-14'),
    ('12–13 February 2025', '2025-02-12', '2025-02-13'),
    ('31 March–2 April 2025', '2025-03-31', '2025-04-02'),
    ('April 25–26, 2025', '2025-04-25', '2025-04-26'),
    ('September 23, 2025', '2025-09-23', '2025-09-23'),
    # Other separators: the word "to", the minus sign, a doubled dash.
    ('September 20 to 26, 2025', '2025-09-20', '2025-09-26'),
    ('August 30 to September 3, 2025', '2025-08-30', '2025-09-03'),
    ('8−10 July', '2025-07-08', '2025-07-10'),
    ('21––23 October', '2025-10-21', '2025-10-23'),
    # Abbreviated month, final full stop.
    ('Jun 15', '2025-06-15', '2025-06-15'),
    ('Sept. 3–4', '2025-09-03', '2025-09-04'),
    ('27–30 August.', '2025-08-27', '2025-08-30'),
    # A trip from December into January ends in the next year.
    ('31 December–2 January', '2025-12-31', '2026-01-02'),
    ('December 26–January 4, 2026', '2025-12-26', '2026-01-04'),
    ('28 December 2025 – 7 January 2026', '2025-12-28', '2026-01-07'),
])
def test_supported_dates(text, start, end):
    assert parse_visit_dates(text, 2025) == (date.fromisoformat(start), date.fromisoformat(end))


@pytest.mark.parametrize('text', [
    '', '29 February', '31 April', '14–12 March', '9 Unknown', 'TBD',
    # No day, several days, typo or text instead of a date: left as anomalies.
    'November', '30 March, 1 April', 'Jule 18–19', 'State visit', '45th G7 summit',
    # A written year must be the section year; only December–January may cross the year.
    '14 February 2024', '30 May–1 April', '31 December 2024–2 January 2025', '15 November–2 January',
])
def test_invalid_or_unsupported_dates_are_rejected(text):
    with pytest.raises(ValueError):
        parse_visit_dates(text, 2025)


def test_normalize_preserves_country_and_source_fields():
    raw = {'date_raw': '9 January', 'year': 2025,
           'host_country_raw': ' Trinidad  and Tobago [1] ', 'details_raw': 'France and Argentina'}
    normalized = normalize_visit(raw)
    assert normalized['host_country_name'] == 'Trinidad and Tobago'
    assert all(normalized[key] == value for key, value in raw.items())
    assert 'start_date' not in raw


@pytest.mark.parametrize(('details', 'host', 'expected'), [
    ('Transited through Italy on the way to the summit.', 'Italy', True),
    ('The delegation made a refueling stop at RAF Mildenhall in the United Kingdom.', 'United Arab Emirates', False),
    ('The delegation made a refueling stop at RAF Mildenhall in the United Kingdom.', 'United Kingdom', True),
    ('The delegation attended a meeting in Rome.', 'Italy', False),
    ('', 'Italy', None),
    (None, 'Italy', None),
])
def test_transit_flag_uses_host_country_guard(details, host, expected):
    normalized = normalize_visit({
        'date_raw': '9 January', 'year': 2025,
        'host_country_raw': host, 'details_raw': details,
    })
    assert normalized['is_transit'] is expected
