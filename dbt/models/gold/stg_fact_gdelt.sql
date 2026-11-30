{{ config(materialized='table', alias='stg_fact_gdelt') }}

-- stg_gdelt_event + conformed dimensions -> candidate rows for fact_gdelt_event.
-- Missing dimension keys stay NULL on purpose: between the two dbt phases (warehouse/dbt_build.py) the quality gate
-- moves those rows to quality_quarantine (rules gdelt_10..12) instead of an inner join silently dropping them.

select
    event.gdelt_event_id,
    event.event_date as event_date_key,
    event_date.date_key as resolved_date_key,
    actor1.country_key as actor1_country_key,
    actor2.country_key as actor2_country_key,
    event_type.event_type_key,
    event.source_url,
    event.goldstein_scale,
    event.avg_tone,
    event.num_mentions
from {{ source('warehouse_staging', 'stg_gdelt_event') }} as event
left join {{ ref('dim_date') }} as event_date
  on event_date.date_key = event.event_date
left join {{ ref('dim_country') }} as actor1
  on actor1.cameo_code = event.actor1_country_code
left join {{ ref('dim_country') }} as actor2
  on actor2.cameo_code = event.actor2_country_code
left join {{ ref('dim_event_type') }} as event_type
  on event_type.cameo_code = event.event_code
