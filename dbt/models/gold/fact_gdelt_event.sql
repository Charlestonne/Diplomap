{{ config(materialized='table', alias='fact_gdelt_event') }}

-- Candidates left by the quality gate. Built without the gate (plain `dbt build`), unresolved rows remain and the
-- not_null tests of schema.yml fail: nothing is dropped silently.

select
    gdelt_event_id,
    resolved_date_key as event_date_key,
    actor1_country_key,
    actor2_country_key,
    event_type_key,
    source_url,
    goldstein_scale,
    avg_tone,
    num_mentions
from {{ ref('stg_fact_gdelt') }}
