from io import StringIO
import logging
import re

import pandas as pd
from bs4 import BeautifulSoup


LOGGER = logging.getLogger(__name__)


# Header variants seen on the English "List of international ... trips made by" pages compared without notes and case. For each contract column the first
# label of its list found in the table wins: a table with both Details and Purpose keeps Details.
COLUMN_LABELS = {
    "Country": ("country", "countries", "country/territory"),
    "Areas visited": (
        "areas visited", "area visited", "areas", "location(s)", "locations", "location",
        "cities visited", "city", "places visited", "place visited",
    ),
    "Date(s)": (
        "date(s)", "dates", "date", "date/s", "dates (s)", "date(s) visited", "dates of visit",
        "date of visit", "visit dates",
    ),
    "Details": (
        "details", "purpose(s)", "purpose (s)", "purpose", "narrative", "engagements", "description",
        "reason", "type of visit", "notes", "note(s)", "note",
    ),
}
TRIP_COLUMNS = tuple(COLUMN_LABELS)
# A trip needs a host country and a date. Some pages have no places or no description column:
# those fields are then left empty (null), as the staging contract allows.
REQUIRED_TRIP_COLUMNS = ("Country", "Date(s)")


def _column_text(column):
    """Return a readable label for a pandas column, including multi-index labels."""
    if isinstance(column, tuple):
        values = [str(value) for value in column if str(value).strip() and not str(value).startswith("Unnamed")]
        column = " ".join(values)
    return " ".join(str(column).replace("\xa0", " ").split())


def _column_label(column):
    """Header text without reference notes, whitespace-normalized and case-folded."""
    without_notes = re.sub(r"\[[^\]]*\]", "", _column_text(column))
    return " ".join(without_notes.split()).casefold()


def _normalize_trip_columns(dataframe):
    """Keep one source column per contract column, chosen by COLUMN_LABELS priority."""
    labels = [_column_label(column) for column in dataframe.columns]
    selected = {}
    for contract_name, accepted_labels in COLUMN_LABELS.items():
        for accepted_label in accepted_labels:
            if accepted_label in labels:
                # The first occurrence if a malformed header repeats a label.
                selected[contract_name] = labels.index(accepted_label)
                break
    trip_dataframe = dataframe.iloc[:, list(selected.values())].copy()
    trip_dataframe.columns = list(selected)
    return trip_dataframe


def get_year_tables(html, year):
    """Return the wikitables of the requested year section as (page_table_index, table) pairs.

    page_table_index is the one-based position of the table among the page's top-level
    wikitables, so that (page, revision, table, row) identifies a row across all years.
    """
    page_html = BeautifulSoup(html, "html.parser")

    year_tables = []
    year_heading_level = None
    inside_year = False
    page_table_index = 0

    # Traverse headings and tables in document order
    for element in page_html.find_all(
        ["h2", "h3", "h4", "h5", "h6", "table"]
    ):
        if element.name.startswith("h"):
            heading_level = int(element.name[1])
            heading_title = element.get_text(" ", strip=True)

            if inside_year and heading_level <= year_heading_level:
                inside_year = False

            if heading_title == str(year):
                year_heading_level = heading_level
                inside_year = True

        elif (
            "wikitable" in element.get("class", [])
            # Ignore tables nested inside another table.
            and element.find_parent("table") is None
        ):
            page_table_index += 1
            if inside_year:
                year_tables.append((page_table_index, element))

    return year_tables


def has_year_section(html, year):
    """Whether the page has a heading that is exactly the year ("2025")."""
    page_html = BeautifulSoup(html, "html.parser")
    return any(
        heading.get_text(" ", strip=True) == str(year)
        for heading in page_html.find_all(["h2", "h3", "h4", "h5", "h6"])
    )


def table_headers(table):
    """Header labels of a table as written on the page, for error messages."""
    try:
        dataframe = pd.read_html(StringIO(str(_flatten_nested_tables(table))))[0]
    except (ValueError, TypeError):
        return []
    return [_column_text(column) for column in dataframe.columns]


def parse_trip_row(linked_cells):
    """Convert (text, first_link) cells into a raw trip dictionary; absent optional columns are None."""
    trip_data = {column_name: None for column_name in TRIP_COLUMNS}
    for column_name, cell_content in linked_cells.items():
        trip_data[column_name] = (
            cell_content[0] if isinstance(cell_content, tuple) else ""
        )

    country_cell = linked_cells["Country"]
    trip_data["country_link"] = (
        country_cell[1] if isinstance(country_cell, tuple) else None
    )
    return trip_data


def _flatten_nested_tables(table):
    """Copy of the table where each nested table (a collapsible "Details" box in a cell) is
    replaced by its text: pandas would otherwise read its rows as extra trips without a date."""
    copy = BeautifulSoup(str(table), "html.parser").table
    for nested in [element for element in copy.find_all("table") if element.find_parent("table") is copy]:
        nested.replace_with(nested.get_text(" ", strip=True))
    return copy


def parse_table(table, *, skip_incompatible=False):
    """Read a trip table and preserve the first country link.

    Wikipedia pages sometimes contain other wikitables in the same year
    section.  Callers can request that those unrelated tables be skipped
    instead of aborting the whole page.
    """
    source_dataframe = pd.read_html(StringIO(str(_flatten_nested_tables(table))), extract_links="body")[0]
    trip_dataframe = _normalize_trip_columns(source_dataframe)

    missing_columns = [
        column_name
        for column_name in REQUIRED_TRIP_COLUMNS
        if column_name not in trip_dataframe.columns
    ]
    if missing_columns:
        headers = [_column_text(column) for column in source_dataframe.columns]
        if skip_incompatible:
            LOGGER.warning(
                "Skipping non-trip Wikipedia table: missing=%s headers=%s",
                missing_columns,
                headers,
            )
            return []
        raise ValueError(
            f"Trip table is missing expected columns: {headers}; missing {missing_columns}"
        )

    linked_trip_rows = trip_dataframe.to_dict(orient="records")
    return [parse_trip_row(linked_cells) for linked_cells in linked_trip_rows]
