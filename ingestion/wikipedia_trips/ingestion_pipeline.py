from datetime import date
import logging
from pathlib import Path

from .storage import find_saved_page, save_raw_page, load_raw_page, DEFAULT_OUTPUT
from .inventory import load_inventory, find_leader, DEFAULT_INVENTORY
from .scraper import fetch_wikipedia_page
from .parser import get_year_tables, has_year_section, parse_table, table_headers
from .normalizer import normalize_visit
from .config import load_analysis_period, DEFAULT_ANALYSIS_CONFIG
from .storage import save_date_normalized_visits, DEFAULT_DATE_NORMALIZED_OUTPUT
from .qid_resolver import resolve_host_country_qids, resolve_leader_qid
from .qid_cache import DEFAULT_QID_CACHE
from .multilateral_matcher import annotate_multilateral_visits
from .storage import save_multilateral_report


LOGGER = logging.getLogger(__name__)


# Extract diplomatic trips for a given leader and year from a Wikipedia page.
def extract_visits(page_title, leader, year):
    page = fetch_wikipedia_page(page_title)
    return extract_page_visits(page, leader, year)


def extract_saved_visits(directory, leader, year):
    """Extract visits from locally saved captures"""
    return extract_page_visits(load_raw_page(directory), leader, year)


def extract_page_visits(page, leader, year):
    """Extract raw visit records from an already loaded page"""
    if page.get("language", "en") != "en":
        raise ValueError("Only English Wikipedia pages are supported")
    tables = get_year_tables(page["text"], year)
    if not tables:
        LOGGER.warning("No Wikipedia trip table found for year %s on page %s", year, page.get("page_title"))
        return []

    visits = []
    skipped_table_headers = 0

    for table_index, table in enumerate(tables, start=1):
        try:
            rows = parse_table(table, skip_incompatible=True)
        except (ValueError, TypeError) as error:
            LOGGER.warning("Skipping unreadable Wikipedia table %s for %s: %s", table_index, year, error)
            continue
        if not rows:
            skipped_table_headers += 1
            continue

        for row_index, row in enumerate(rows, start=1):
            visits.append({
                "leader": leader,
                "year": year,
                "host_country_raw": row["Country"],
                "host_country_link": row["country_link"],
                "wiki_language": page.get("language", "en"),
                "areas_visited_raw": row["Areas visited"],
                "date_raw": row["Date(s)"],
                "details_raw": row["Details"],
                "wiki_page_id": page["pageid"],
                "wiki_revision_id": page["revid"],
                "source_table_index": table_index,
                "source_row_index": row_index,
            })

    if not visits:
        LOGGER.warning(
            "No compatible Wikipedia trip table found for %s; checked %s tables (%s skipped)",
            year,
            len(tables),
            skipped_table_headers,
        )
    return visits

# Save the raw source pages before any parsing.
def collect_pages(inventory=DEFAULT_INVENTORY, output=DEFAULT_OUTPUT, refresh=False):
    """Collect inventory pages once; optionally refresh existing captures."""
    paths = []
    for leader in load_inventory(inventory):
        for source in leader["trips_pages"]:
            if not refresh:
                existing_path = find_saved_page(leader["leader_id"], source, output)
                if existing_path is not None:
                    paths.append(existing_path)
                    continue
            page = fetch_wikipedia_page(source["title"], language=source["language"])
            path = save_raw_page(leader["leader_id"], source, page, output)
            paths.append(path)
    return paths


def normalize_and_filter_visit_dates(raw_visits, analysis_start, analysis_end):
    """Normalize dates and select visits starting within the inclusive period"""
    visits = []
    anomalies = []
    excluded_count = 0
    for raw_visit in raw_visits:
        try:
            normalized_visit = normalize_visit(raw_visit)
        except (ValueError, TypeError, IndexError) as error:
            anomalies.append({
                **raw_visit,
                "error_code": "invalid_visit_date",
                "error_reason": str(error),
            })
            continue

        visit_start = date.fromisoformat(normalized_visit["start_date"])
        if analysis_start <= visit_start <= analysis_end:
            visits.append(normalized_visit)
        else:
            excluded_count += 1
    return visits, anomalies, excluded_count


# Above this share of unreadable date cells, the page's date format has probably changed.
MAX_INVALID_DATE_SHARE = 0.2


def check_page_extraction(page, leader, year, raw_visits, anomalies):
    """Turn an empty or poor extraction into explicit messages instead of a silent zero.

    Returns (issues, warnings). Issues mean the page could not be read as expected and must
    stop the pipeline; warnings are expected cases worth reporting. Missing-table cases are
    also appended to anomalies so that the anomaly file states the reason.
    """
    title = page.get("page_title") or page["pageid"]
    location = f"{title} (revision {page['revid']}), {year}"
    issues, warnings = [], []
    if not raw_visits:
        if not has_year_section(page["text"], year):
            code = "year_section_missing"
            reason = (f"No '{year}' heading on the page: no trip that year (e.g. not yet in office), "
                      f"or the sections were renamed. Remove {year} from leaders.yaml if expected.")
            warnings.append(f"{location}: {reason}")
        else:
            code = "no_compatible_trip_table"
            headers = [table_headers(table) for table in get_year_tables(page["text"], year)]
            reason = (f"The '{year}' section has {len(headers)} table(s) but none with a country and "
                      f"a date column; headers found: {headers}. Add the labels to COLUMN_LABELS "
                      f"in ingestion/wikipedia_trips/parser.py.")
            issues.append(f"{location}: {reason}")
        anomalies.append({
            "leader": leader,
            "year": year,
            "wiki_page_id": page["pageid"],
            "wiki_revision_id": page["revid"],
            "error_code": code,
            "error_reason": reason,
        })
        return issues, warnings

    invalid_dates = [anomaly["date_raw"] for anomaly in anomalies if anomaly.get("error_code") == "invalid_visit_date"]
    if len(invalid_dates) > MAX_INVALID_DATE_SHARE * len(raw_visits):
        issues.append(
            f"{location}: {len(invalid_dates)} of {len(raw_visits)} date cells could not be read "
            f"(more than {MAX_INVALID_DATE_SHARE:.0%}), e.g. {invalid_dates[:5]}. "
            f"Extend the date parser in ingestion/wikipedia_trips/normalizer.py."
        )
    elif invalid_dates:
        warnings.append(f"{location}: {len(invalid_dates)} of {len(raw_visits)} date cells left as anomalies: "
                        f"{invalid_dates[:5]}")
    return issues, warnings


def normalize_saved_visit_dates(
    directory, leader, year, output=DEFAULT_DATE_NORMALIZED_OUTPUT,
    analysis_config=DEFAULT_ANALYSIS_CONFIG,
    resolve_qids=False, qid_cache=DEFAULT_QID_CACHE, refresh_qids=False,
    inventory=DEFAULT_INVENTORY,
    include_multilateral=False,
):
    """Extract a saved page, normalize dates, filter and persist the results"""
    analysis_start, analysis_end = load_analysis_period(analysis_config)
    page = load_raw_page(directory)
    if resolve_qids:
        leader_config = find_leader(leader, inventory)
        if page.get("leader_local_id") and page["leader_local_id"] != leader_config["leader_id"]:
            raise ValueError("The selected leader does not match the saved page's metadata")
        leader = leader_config["leader_name"]
    raw_visits = extract_page_visits(page, leader, year)
    visits, anomalies, excluded_count = normalize_and_filter_visit_dates(
        raw_visits, analysis_start, analysis_end
    )
    issues, warnings = check_page_extraction(page, leader, year, raw_visits, anomalies)
    if resolve_qids:
        visits = resolve_host_country_qids(visits, qid_cache, refresh_qids)
        visits = resolve_leader_qid(visits, leader_config, qid_cache, refresh_qids)
    if include_multilateral:
        visits, multilateral_report = annotate_multilateral_visits(visits, page, year)
    # Separate captures and extraction years to avoid mixing their results.
    destination = (
        Path(output) / page["language"] / str(page["pageid"])
        / str(page["revid"]) / str(year)
        / f"{analysis_start}_{analysis_end}"
    )
    if resolve_qids:
        destination = destination / "qid_resolved"
    if include_multilateral:
        destination = destination / "multilateral"
    save_date_normalized_visits(visits, anomalies, destination)
    if include_multilateral:
        save_multilateral_report(multilateral_report, destination)
    return {
        "output": destination,
        "extracted": len(raw_visits),
        "normalized": len(visits),
        "anomalies": len(anomalies),
        "excluded": excluded_count,
        "issues": issues,
        "warnings": warnings,
    }
