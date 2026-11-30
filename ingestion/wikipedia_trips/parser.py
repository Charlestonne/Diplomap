from io import StringIO
import logging
import re

import pandas as pd
from bs4 import BeautifulSoup


LOGGER = logging.getLogger(__name__)


REQUIRED_TRIP_COLUMNS = ("Country", "Areas visited", "Date(s)", "Details")
DATE_COLUMN_ALIASES = {
    "date": "Date(s)",
    "dates": "Date(s)",
    "date(s)": "Date(s)",
    "date(s) visited": "Date(s)",
    "dates of visit": "Date(s)",
    "date of visit": "Date(s)",
    "visit dates": "Date(s)",
}


def _column_text(column):
    """Return a readable label for a pandas column, including multi-index labels."""
    if isinstance(column, tuple):
        values = [str(value) for value in column if str(value).strip() and not str(value).startswith("Unnamed")]
        column = " ".join(values)
    return " ".join(str(column).replace("\xa0", " ").split())


def _canonical_column_name(column):
    """Map small header variations found on English Wikipedia pages to the contract names."""
    text = _column_text(column)
    without_notes = re.sub(r"\[[^\]]*\]", "", text)
    normalized = " ".join(without_notes.split()).casefold()
    return DATE_COLUMN_ALIASES.get(normalized, text)


def _normalize_trip_columns(dataframe):
    """Normalize headers and remove technical empty columns created by HTML tables."""
    renamed_columns = [_canonical_column_name(column) for column in dataframe.columns]
    keep_columns = list(dict.fromkeys(
        column
        for column in renamed_columns
        if not column.casefold().startswith("unnamed")
    ))
    dataframe = dataframe.copy()
    dataframe.columns = renamed_columns
    # Keep only the first occurrence if a malformed header repeats a column name.
    dataframe = dataframe.loc[:, ~dataframe.columns.duplicated()]
    return dataframe.loc[:, keep_columns]


def get_year_tables(html, year):
    """Return Wikipedia tables inside the requested year section"""
    page_html = BeautifulSoup(html, "html.parser")

    year_tables = []
    year_heading_level = None
    inside_year = False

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
            inside_year
            and "wikitable" in element.get("class", [])
            # Ignore tables nested inside another table.
            and element.find_parent("table") is None
        ):
            year_tables.append(element)

    return year_tables


def parse_trip_row(linked_cells):
    """Convert (text, first_link) cells into a raw trip dictionary"""
    trip_data = {}
    for column_name, cell_content in linked_cells.items():
        trip_data[column_name] = (
            cell_content[0] if isinstance(cell_content, tuple) else ""
        )

    country_cell = linked_cells["Country"]
    trip_data["country_link"] = (
        country_cell[1] if isinstance(country_cell, tuple) else None
    )
    return trip_data


def parse_table(table, *, skip_incompatible=False):
    """Read a trip table and preserve the first country link.

    Wikipedia pages sometimes contain other wikitables in the same year
    section.  Callers can request that those unrelated tables be skipped
    instead of aborting the whole page.
    """
    trip_dataframe = pd.read_html(StringIO(str(table)), extract_links="body")[0]
    trip_dataframe = _normalize_trip_columns(trip_dataframe)

    missing_columns = [
        column_name
        for column_name in REQUIRED_TRIP_COLUMNS
        if column_name not in trip_dataframe.columns
    ]
    if missing_columns:
        if skip_incompatible:
            LOGGER.warning(
                "Skipping non-trip Wikipedia table: missing=%s headers=%s",
                missing_columns,
                list(trip_dataframe.columns),
            )
            return []
        raise ValueError(
            "Trip table is missing expected columns: "
            f"{list(trip_dataframe.columns)}; missing {missing_columns}"
        )

    linked_trip_rows = trip_dataframe[list(REQUIRED_TRIP_COLUMNS)].to_dict(orient="records")
    return [parse_trip_row(linked_cells) for linked_cells in linked_trip_rows]
