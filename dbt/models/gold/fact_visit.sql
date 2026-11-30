{{ config(materialized='table', alias='fact_visit') }}

-- Candidates left by the quality gate. Built without the gate (plain `dbt build`), invalid rows remain and the
-- tests of schema.yml fail: nothing is dropped silently.

select
    -- Deterministic order: the same input always gives the same keys (unique after rule visit_07).
    row_number() over (order by start_date_key, leader_id, host_country_iso3)::bigint as visit_key,
    leader_key,
    visitor_country_key,
    host_country_key,
    start_date_key,
    end_date_key,
    duration_days,
    is_multilateral,
    is_transit,
    matched_in_gdelt,
    wiki_page_id,
    wiki_revision_id,
    pre_window_start,
    pre_window_end,
    post_window_start,
    post_window_end
from {{ ref('stg_fact_visit') }}
