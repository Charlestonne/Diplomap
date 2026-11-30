{{ config(materialized='table', alias='fact_gdelt_event') }}

select
    event.gdelt_event_id,
    event_date.date_key as event_date_key,
    actor1.country_key as actor1_country_key,
    actor2.country_key as actor2_country_key,
    event_type.event_type_key,
    event.source_url,
    event.goldstein_scale,
    event.avg_tone,
    event.num_mentions
from {{ source('warehouse_staging', 'stg_gdelt_event') }} as event
join {{ ref('dim_date') }} as event_date
  on event_date.date_key = event.event_date
join {{ ref('dim_country') }} as actor1
  on actor1.cameo_code = event.actor1_country_code
join {{ ref('dim_country') }} as actor2
  on actor2.cameo_code = event.actor2_country_code
join {{ ref('dim_event_type') }} as event_type
  on event_type.cameo_code = event.event_code
