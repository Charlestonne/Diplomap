{{ config(materialized='table', alias='stg_fact_visit') }}

-- stg_visit + dimensions -> candidate rows of fact_visit, before the quality gate (rules visit_01..07 of
-- warehouse/quality_gate/checks.sql, run between the two dbt phases of warehouse/dbt_build.py).
-- A missing key gives a NULL on purpose: the gate quarantines the row with its reason instead of dropping it.
-- The visitor country is the country represented by the dim_leader version valid on the first day of the visit
-- (table_contracts/README.md).

with latest_visits as (
    select *
    from {{ source('warehouse_staging', 'stg_visit') }}
    qualify row_number() over (
        partition by wiki_language, wiki_page_id, wiki_revision_id,
                     source_table_index, source_row_index
        order by collection_id desc, loaded_at desc
    ) = 1
)
select
    visit.leader_qid as leader_id,
    visit.host_country_iso3,
    leader.leader_key,
    leader.represented_country_key as visitor_country_key,
    host.country_key as host_country_key,
    visit.start_date as start_date_key,
    visit.end_date as end_date_key,
    visit.duration_days,
    visit.is_multilateral,
    visit.is_transit,
    -- Visit also coded in GDELT: CAMEO 042 (make a visit) or 043 (host a visit), same pair in either order,
    -- event date inside the visit days.
    exists (
        select 1
        from {{ source('warehouse_staging', 'stg_gdelt_event') }} as event
        join {{ ref('dim_country') }} as actor1
          on actor1.cameo_code = event.actor1_country_code
        join {{ ref('dim_country') }} as actor2
          on actor2.cameo_code = event.actor2_country_code
        where event.event_code in ('042', '043')
          and event.event_date between visit.start_date and visit.end_date
          and (
                (actor1.country_key = leader.represented_country_key and actor2.country_key = host.country_key)
             or (actor2.country_key = leader.represented_country_key and actor1.country_key = host.country_key)
          )
    ) as matched_in_gdelt,
    visit.wiki_page_id,
    visit.wiki_revision_id,
    visit.start_date - cast({{ var('analysis_window_days') }} as integer) as pre_window_start,
    visit.start_date - 1 as pre_window_end,
    visit.end_date + 1 as post_window_start,
    visit.end_date + cast({{ var('analysis_window_days') }} as integer) as post_window_end
from latest_visits as visit
left join {{ ref('dim_leader') }} as leader
  on leader.leader_id = visit.leader_qid
 and visit.start_date between leader.valid_from and coalesce(leader.valid_to, date '9999-12-31')
left join {{ ref('dim_country') }} as host
  on host.iso3_code = visit.host_country_iso3
