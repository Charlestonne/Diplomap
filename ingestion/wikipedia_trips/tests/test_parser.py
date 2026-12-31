# This test module will verify Wikipedia parsing behavior using representative sample pages.
import pytest
from bs4 import BeautifulSoup

from ingestion.wikipedia_trips.parser import parse_table


def _table(headers, cells):
    head = "".join(f"<th>{header}</th>" for header in headers)
    body = "".join(f"<td>{cell}</td>" for cell in cells)
    html = f'<table class="wikitable"><tr>{head}</tr><tr>{body}</tr></table>'
    return BeautifulSoup(html, "html.parser").table


CELLS = {
    "country": '<a href="/wiki/Egypt">Egypt</a>', "areas": "Cairo", "date": "14 February", "details": "State visit.",
}
# Role of each header in the cases below; any other header gets an unrelated value.
ROLES = {
    "country": "country", "countries": "country", "country/territory": "country",
    "areas visited": "areas", "area visited": "areas", "location": "areas", "locations": "areas",
    "location(s)": "areas", "city": "areas", "places visited": "areas", "place visited": "areas",
    "date(s)": "date", "dates": "date", "date": "date", "date/s": "date", "dates (s)": "date",
    "details": "details", "purpose(s)": "details", "notes": "details", "engagements": "details",
    "narrative": "details", "type of visit": "details", "reason": "details",
}


@pytest.mark.parametrize("headers", [
    ["Country", "Areas visited", "Date(s)", "Details"],
    ["Country", "Location", "Date(s)", "Purpose(s)", "Ref.", "Note(s)"],
    ["", "Dates", "Country", "Locations", "Details", "Image"],
    ["Country", "Areas visited", "Date(s)", "Notes", "Photograph"],
    ["#", "Country", "Areas Visited", "Dates", "Details"],
    ["Country", "Location(s)", "Dates", "Details"],
    ["Country", "Date/s", "Engagements", "Ref.", "City"],
    ["Date", "Country", "City", "Type of visit"],
    ["Date", "Countries", "Places visited", "Narrative"],
    ["#", "Country/Territory", "Location", "Date", "Details", "Image"],
    ["Country", "Area visited", "Dates (s)", "Details", "Ref"],
    ["Country", "Location(s)", "Date", "Reason"],
])
def test_header_variants_of_the_trip_pages_are_read(headers):
    cells = [CELLS.get(ROLES.get(header.casefold()), "x") for header in headers]

    rows = parse_table(_table(headers, cells))

    assert rows == [{
        "Country": "Egypt", "Areas visited": "Cairo", "Date(s)": "14 February",
        "Details": "State visit.", "country_link": "/wiki/Egypt",
    }]


def test_details_is_preferred_to_purpose_and_purpose_to_notes():
    headers = ["Country", "Area visited", "Dates (s)", "Purpose (s)", "Details", "Notes"]
    cells = [CELLS["country"], "Lahore", "2 May", "Official visit", "Met the president.", "Side remark"]

    assert parse_table(_table(headers, cells))[0]["Details"] == "Met the president."
    assert parse_table(_table(["Country", "Location", "Date(s)", "Purpose(s)", "Note(s)"],
                              [CELLS["country"], "Cairo", "2 May", "State visit.", "Side remark"]))[0]["Details"] \
        == "State visit."


def test_places_and_details_are_optional():
    rows = parse_table(_table(["Country", "Location", "Date"], [CELLS["country"], "Cairo", "14 February"]))

    assert rows == [{
        "Country": "Egypt", "Areas visited": "Cairo", "Date(s)": "14 February",
        "Details": None, "country_link": "/wiki/Egypt",
    }]


@pytest.mark.parametrize("headers", [
    ["Number of visits", "Country"],
    ["Country", "Scheduled date", "Suspension date", "Notes"],
    ["Region", "Areas visited", "Date(s)", "Details"],
])
def test_a_table_without_a_country_and_a_date_is_skipped(headers):
    table = _table(headers, ["x"] * len(headers))

    assert parse_table(table, skip_incompatible=True) == []


def test_a_collapsible_table_nested_in_a_cell_adds_no_row():
    nested = '<table class="wikitable collapsible"><tr><th>Details</th></tr><tr><td>Met the president.</td></tr></table>'
    table = _table(["Country", "Areas visited", "Date(s)", "Purpose(s)", "Notes"],
                   [CELLS["country"], "Cairo", "14 February", "Summit", nested])

    rows = parse_table(table)

    assert len(rows) == 1
    assert rows[0]["Date(s)"] == "14 February" and rows[0]["Details"] == "Summit"
