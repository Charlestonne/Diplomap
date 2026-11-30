{{ config(materialized='view', alias='v_kpi_visit') }}

-- v_kpi_visit: one row per visit, PRE vs POST indicators computed on v_visit_event.
-- Reading of the measures: warehouse/profiling/gdelt_measures.md (P2-11).
--   tone       = media tone of the articles that reported the events, not the tone of the relationship;
--   goldstein  = mix of event types, not their intensity; a visit mechanically adds cooperative events;
--   coop_share = share of cooperative events (quad class 1-2); same signal as Goldstein, easier to read.
-- Means are per event (not weighted by mentions). A window with no event gives NULL means and NULL deltas.

with window_measures as (
    select
        visit.visit_key,
        count(event.gdelt_event_id) filter (where event.visit_window = 'PRE') as n_events_pre,
        count(event.gdelt_event_id) filter (where event.visit_window = 'POST') as n_events_post,
        avg(event.avg_tone) filter (where event.visit_window = 'PRE') as tone_pre,
        avg(event.avg_tone) filter (where event.visit_window = 'POST') as tone_post,
        avg(event.goldstein_scale) filter (where event.visit_window = 'PRE') as goldstein_pre,
        avg(event.goldstein_scale) filter (where event.visit_window = 'POST') as goldstein_post,
        avg(event.is_cooperative::integer) filter (where event.visit_window = 'PRE') as coop_share_pre,
        avg(event.is_cooperative::integer) filter (where event.visit_window = 'POST') as coop_share_post
    from {{ ref('fact_visit') }} as visit
    left join {{ ref('v_visit_event') }} as event on event.visit_key = visit.visit_key
    group by visit.visit_key
)
select
    measures.visit_key,
    measures.n_events_pre,
    measures.n_events_post,
    measures.coop_share_pre,
    measures.coop_share_post,
    measures.coop_share_post - measures.coop_share_pre as delta_coop_share,
    measures.tone_pre,
    measures.tone_post,
    measures.tone_post - measures.tone_pre as delta_tone,
    measures.goldstein_pre,
    measures.goldstein_post,
    measures.goldstein_post - measures.goldstein_pre as delta_goldstein,
    -- ponytail: threshold of 10 events proposed in gdelt_measures.md, to revisit on the real visits.
    least(measures.n_events_pre, measures.n_events_post) < 10 as is_low_volume,
    -- Another visit of the same country pair (either direction) whose PRE..POST span meets this one:
    -- some events are attributed to both visits and their effects cannot be separated.
    exists (
        select 1
        from {{ ref('fact_visit') }} as other_visit
        join {{ ref('fact_visit') }} as current_visit on current_visit.visit_key = measures.visit_key
        where other_visit.visit_key <> current_visit.visit_key
          and least(other_visit.visitor_country_key, other_visit.host_country_key)
              = least(current_visit.visitor_country_key, current_visit.host_country_key)
          and greatest(other_visit.visitor_country_key, other_visit.host_country_key)
              = greatest(current_visit.visitor_country_key, current_visit.host_country_key)
          and other_visit.pre_window_start <= current_visit.post_window_end
          and current_visit.pre_window_start <= other_visit.post_window_end
    ) as has_overlap
from window_measures as measures
