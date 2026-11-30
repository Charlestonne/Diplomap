{{ config(materialized='view', alias='v_visit_event') }}

select
    visit.visit_key,
    event.gdelt_event_id,
    case when event.event_date_key <= visit.pre_window_end then 'PRE' else 'POST' end as visit_window,
    case when event.event_date_key <= visit.pre_window_end
         then (event.event_date_key - visit.start_date_key)::integer
         else (event.event_date_key - visit.end_date_key)::integer
    end as day_offset,
    event.event_date_key,
    event.actor1_country_key,
    event.actor2_country_key,
    event.event_type_key,
    event_type.cameo_code,
    event_type.is_cooperative,
    event.goldstein_scale,
    event.avg_tone,
    event.num_mentions,
    event.source_url
from {{ ref('fact_visit') }} as visit
join {{ ref('fact_gdelt_event') }} as event
  on (
       (event.actor1_country_key = visit.visitor_country_key and event.actor2_country_key = visit.host_country_key)
    or (event.actor1_country_key = visit.host_country_key and event.actor2_country_key = visit.visitor_country_key)
  )
 and (
       event.event_date_key between visit.pre_window_start and visit.pre_window_end
    or event.event_date_key between visit.post_window_start and visit.post_window_end
  )
join {{ ref('dim_event_type') }} as event_type on event_type.event_type_key = event.event_type_key
