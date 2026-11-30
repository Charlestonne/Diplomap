{{ config(materialized='view', alias='v_visit_event') }}

-- v_visit_event: GDELT events attributed to a visit, one row per (visit, event). Rules fixed at C-02:
--   1. the pair is the visitor and host countries of the visit, in either direction (actor 1 or actor 2);
--   2. the pair is between countries, not leaders: any event between the two states counts;
--   3. multilateral visits are treated the same way: only the visitor-host pair, not the other participants;
--   4. overlapping windows are left as is: an event inside the windows of two visits is attributed to both.
-- An event is kept when its date is inside the PRE or the POST window; events during the visit days are not.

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
