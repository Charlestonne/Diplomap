import re
from datetime import date

from .transit import is_transit

MONTHS = {
    "january": 1, "february": 2, "march": 3,
    "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9,
    "october": 10, "november": 11, "december": 12,
}
# Abbreviations seen in the date cells ("Jun 15", "Sept 3"); kept apart from MONTHS, whose full
# names also build the multilateral date pattern.
MONTH_ABBREVIATIONS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
# Range separators: hyphen, en dash, em dash, minus sign, repeated dashes, or the word "to".
RANGE_SEPARATOR = re.compile(r"\s*(?:[-\u2013\u2014\u2212]+|\bto\b)\s*")


def _month_number(token):
    return MONTHS.get(token) or MONTH_ABBREVIATIONS.get(token)


def _parse_date_part(text):
    """Read one side of a date: '12 March', 'March 12', '12', 'March', each optionally with a year.

    Returns (day or None, month or None, year or None).
    """
    tokens = re.sub(r"[.,]", " ", text).casefold().split()
    explicit_year = None
    if tokens and re.fullmatch(r"\d{4}", tokens[-1]):
        explicit_year = int(tokens.pop())
    days = [token for token in tokens if token.isdigit()]
    months = [token for token in tokens if not token.isdigit()]
    if len(days) > 1 or len(months) > 1 or not tokens:
        raise ValueError(f"Unsupported date: {text}")
    month = None
    if months:
        month = _month_number(months[0])
        if month is None:
            raise ValueError(f"Unknown month: {months[0]}")
    return (int(days[0]) if days else None), month, explicit_year


def _parse_dates(date_text, year):
    """Parse a cleaned date cell within the page section's year.

    Supported: '12 March', 'March 12', '12–14 March', 'March 12–14', '31 March–2 April',
    'March 31 to April 2', each optionally followed by the year ('12–14 March 2025',
    'March 12–14, 2025'). A written start year must be the section year. A range may only
    cross into the next year from December to January ('30 December–2 January').
    """
    parts = RANGE_SEPARATOR.split(date_text)
    if len(parts) > 2:
        raise ValueError(f"Unsupported date: {date_text}")
    if len(parts) == 1:
        day, month, explicit_year = _parse_date_part(parts[0])
        if day is None or month is None:
            raise ValueError(f"Unsupported date: {date_text}")
        if explicit_year not in (None, year):
            raise ValueError(f"Date year {explicit_year} differs from section year {year}: {date_text}")
        visit_date = date(year, month, day)
        return visit_date, visit_date

    start_day, start_month, start_year = _parse_date_part(parts[0])
    end_day, end_month, end_year = _parse_date_part(parts[1])
    if start_day is None or end_day is None:
        raise ValueError(f"Unsupported date: {date_text}")
    # In '12–14 March' the start takes the end's month; in 'March 12–14' the end takes the start's.
    start_month = start_month or end_month
    end_month = end_month or start_month
    if start_month is None:
        raise ValueError(f"Unsupported date: {date_text}")
    crosses_year = start_month == 12 and end_month == 1
    if start_year is None:
        start_year = year if crosses_year or end_year is None else end_year
    if end_year is None:
        end_year = start_year + 1 if crosses_year else start_year
    if start_year != year or end_year != start_year + crosses_year:
        raise ValueError(f"Date year differs from section year {year}: {date_text}")
    start_date = date(start_year, start_month, start_day)
    end_date = date(end_year, end_month, end_day)
    if end_date < start_date:
        raise ValueError(f"End date precedes start date: {date_text}")
    return start_date, end_date


def clean_date_text(date_text):
    """Remove Wikipedia reference markers and normalize whitespace"""
    text_without_notes = re.sub(r"\[[^\]]*\]", "", date_text)
    return " ".join(text_without_notes.split())


def parse_visit_dates(date_raw, year):
    """Return a start and end date for either a single day or a range."""
    date_text = clean_date_text(date_raw)
    if not date_text:
        raise ValueError("Visit date is empty")

    return _parse_dates(date_text, year)


def clean_country_name(country_raw):
    """Remove reference markers and extra spaces without splitting the name."""
    country_without_notes = re.sub(r"\[[^\]]*\]", "", country_raw)
    return " ".join(country_without_notes.split())


def normalize_visit(visit):
    """Add normalized dates and country name while preserving raw fields."""
    start_date, end_date = parse_visit_dates(visit["date_raw"], visit["year"])
    return {
        **visit,
        "host_country_name": clean_country_name(visit["host_country_raw"]),
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "is_transit": is_transit(visit.get("details_raw"), visit.get("host_country_raw")),
    }
