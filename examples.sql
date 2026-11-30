-- Business queries on the serving views of the published warehouse (warehouse/views/):
-- v_visit, v_visit_event, v_kpi_visit. Run on the sample warehouse by warehouse/tests/test_examples_sql.py.
-- Each statement ends with a semicolon and no comment contains one: the test splits the file on it.
-- Windows are 15 days before and after a visit. v_kpi_visit flags a visit as low volume when a window has fewer than 10 events.

-- BUILD kpi_visit_day. One row per visit and per day of its PRE and POST windows (15 + 15 rows), including days
-- without event, so that sums stay exact. It is derived from the views and can be rebuilt at any time. It is a
-- temporary table here, not part of schema.sql.
-- day_offset: -15..-1 before the arrival, +1..+15 after the departure. is_window_overlapping: the day also belongs
-- to a PRE or POST window of another visit of the same country pair, in either direction.
create or replace temp table kpi_visit_day as
with days as (
   select v.visit_key,
          'PRE' as window_period,
          cast(g.d as date) as date_key,
          cast(g.d as date) - v.start_date as day_offset
     from v_visit v,
          generate_series(v.pre_window_start, v.pre_window_end, interval 1 day) as g(d)
   union all
   select v.visit_key,
          'POST',
          cast(g.d as date),
          cast(g.d as date) - v.end_date
     from v_visit v,
          generate_series(v.post_window_start, v.post_window_end, interval 1 day) as g(d)
)
select d.visit_key,
       d.date_key,
       d.window_period,
       cast(d.day_offset as integer) as day_offset,
       count(e.gdelt_event_id) as n_events,
       count(e.gdelt_event_id) filter (where e.is_cooperative) as n_cooperative,
       coalesce(sum(e.avg_tone), 0) as sum_avg_tone,
       coalesce(sum(e.goldstein_scale), 0) as sum_goldstein,
       exists (
          select 1
            from v_visit a
            join v_visit o
              on o.visit_key <> a.visit_key
             and least(o.visitor_iso3, o.host_iso3) = least(a.visitor_iso3, a.host_iso3)
             and greatest(o.visitor_iso3, o.host_iso3) = greatest(a.visitor_iso3, a.host_iso3)
           where a.visit_key = d.visit_key
             and d.date_key between o.pre_window_start and o.post_window_end
             and d.date_key not between o.start_date and o.end_date
       ) as is_window_overlapping
  from days d
  left join v_visit_event e
    on e.visit_key = d.visit_key
   and e.event_date_key = d.date_key
 group by d.visit_key,
          d.date_key,
          d.window_period,
          d.day_offset;

-- BQ1. Where did each leader travel, and how often?
-- This query lists each leader's destination countries, visit count, and total days spent there.
select leader_name,
       host_country_name as host_country,
       count(*) as n_visits,
       sum(duration_days) as days_on_site
  from v_visit
 group by leader_id,
          leader_name,
          host_country_name
 order by leader_name,
          n_visits desc;

-- BQ2. How did the media tone of bilateral GDELT events change before and after each visit?
-- This query compares the average media tone and number of bilateral events before and after each visit.
-- Tone is the tone of the articles, not of the relationship (warehouse/profiling/gdelt_measures.md).
select v.leader_name,
       v.host_country_name as host_country,
       v.start_date,
       k.tone_pre,
       k.tone_post,
       k.delta_tone,
       k.n_events_pre as n_pre,
       k.n_events_post as n_post,
       k.is_low_volume
  from v_kpi_visit k
  join v_visit v
    on v.visit_key = k.visit_key
 order by k.delta_tone desc nulls last;

-- BQ3. How did the cooperative or conflictual character of bilateral events change?
-- This query measures how the cooperative share and the Goldstein mean changed between the pre-visit and post-visit periods.
-- The cooperative share is the headline figure, Goldstein reflects the mix of event types.
select v.leader_name,
       v.host_country_name as host_country,
       v.start_date,
       k.delta_coop_share,
       k.delta_goldstein,
       k.n_events_pre as n_pre,
       k.n_events_post as n_post,
       k.is_low_volume,
       k.has_overlap
  from v_kpi_visit k
  join v_visit v
    on v.visit_key = k.visit_key
 order by k.delta_coop_share desc nulls last;

-- BQ4. Which bilateral events occurred around a visit, and which source URLs are attached?
-- This query returns the bilateral events surrounding a visit (parameter $visit_key), including CAMEO descriptions and source URLs.
select e.visit_window as window_period,
       e.day_offset,
       e.event_date_key,
       e.cameo_code,
       t.event_description,
       e.is_cooperative,
       e.goldstein_scale,
       e.avg_tone,
       e.num_mentions,
       e.source_url
  from v_visit_event e
  join dim_event_type t using (event_type_key)
 where e.visit_key = $visit_key
 order by e.event_date_key,
          e.num_mentions desc;

-- BQ5. How are leaders and countries connected through travel?
-- Edges of the Network view: one row per leader and pair of countries. The Neo4j projection
-- (warehouse/diplomatic_graph/) rebuilds the same graph from the star schema.
select leader_id,
       leader_name,
       visitor_country_name as from_country,
       host_country_name as to_country,
       count(*) as n_visits,
       min(start_date) as first_visit
  from v_visit
 group by leader_id,
          leader_name,
          visitor_country_name,
          host_country_name
 order by leader_name,
          to_country;

-- BQ5b. Besides the graph, the reciprocal visits between pairs of countries.
-- This query pairs each visit with a later visit in the opposite direction.
select v1.visitor_country_name as country_a,
       v1.host_country_name as country_b,
       v1.start_date as visit_a_to_b,
       v2.start_date as return_visit_b_to_a
  from v_visit v1
  join v_visit v2
    on v2.visitor_iso3 = v1.host_iso3
   and v2.host_iso3 = v1.visitor_iso3
   and v2.start_date > v1.start_date
 order by visit_a_to_b;

-- KPI. The deltas of v_kpi_visit recomputed from kpi_visit_day, with the low-volume threshold of 10 events.
-- It must give the same figures as v_kpi_visit (checked by the test).
with w as (
   select visit_key,
          sum(n_events) filter (where window_period = 'PRE') as n_pre,
          sum(n_events) filter (where window_period = 'POST') as n_post,
          sum(sum_avg_tone) filter (where window_period = 'PRE') / nullif(sum(n_events) filter (where window_period = 'PRE'), 0) as tone_pre,
          sum(sum_avg_tone) filter (where window_period = 'POST') / nullif(sum(n_events) filter (where window_period = 'POST'), 0) as tone_post,
          sum(sum_goldstein) filter (where window_period = 'PRE') / nullif(sum(n_events) filter (where window_period = 'PRE'), 0) as goldstein_pre,
          sum(sum_goldstein) filter (where window_period = 'POST') / nullif(sum(n_events) filter (where window_period = 'POST'), 0) as goldstein_post,
          sum(n_cooperative) filter (where window_period = 'PRE') * 1.0 / nullif(sum(n_events) filter (where window_period = 'PRE'), 0) as coop_pre,
          sum(n_cooperative) filter (where window_period = 'POST') * 1.0 / nullif(sum(n_events) filter (where window_period = 'POST'), 0) as coop_post
     from kpi_visit_day
    group by visit_key
)
select visit_key,
       n_pre,
       n_post,
       tone_post - tone_pre as delta_tone,
       goldstein_post - goldstein_pre as delta_goldstein,
       coop_post - coop_pre as delta_coop_share,
       least(n_pre, n_post) < 10 as is_low_volume
  from w
 order by visit_key;
