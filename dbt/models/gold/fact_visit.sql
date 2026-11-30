{{ config(materialized='table', alias='fact_visit') }}

with latest_visits as (
    select *
    from {{ source('warehouse_staging', 'stg_visit') }}
    qualify row_number() over (
        partition by wiki_language, wiki_page_id, wiki_revision_id,
                     source_table_index, source_row_index
        order by collection_id desc, loaded_at desc
    ) = 1
), visit_rows as (
    select
        visit.*,
        leader.leader_key,
        visitor.country_key as visitor_country_key,
        host.country_key as host_country_key
    from latest_visits as visit
    join {{ ref('dim_leader') }} as leader
      on leader.leader_id = visit.leader_qid
     and leader.valid_from <= visit.start_date
     and (leader.valid_to is null or leader.valid_to >= visit.start_date)
    join {{ ref('dim_country') }} as visitor
      on visitor.iso3_code = visit.visitor_country_iso3
    join {{ ref('dim_country') }} as host
      on host.iso3_code = visit.host_country_iso3
), matched as (
    select
        visit_rows.*,
        exists (
            select 1
            from {{ source('warehouse_staging', 'stg_gdelt_event') }} as event
            join {{ ref('dim_country') }} as actor1
              on actor1.cameo_code = event.actor1_country_code
            join {{ ref('dim_country') }} as actor2
              on actor2.cameo_code = event.actor2_country_code
            where event.event_code in ('042', '043')
              and event.event_date between visit_rows.start_date and visit_rows.end_date
              and (
                    (actor1.country_key = visit_rows.visitor_country_key
                     and actor2.country_key = visit_rows.host_country_key)
                 or (actor2.country_key = visit_rows.visitor_country_key
                     and actor1.country_key = visit_rows.host_country_key)
              )
        ) as matched_in_gdelt
    from visit_rows
)
select
    row_number() over (
        order by wiki_page_id, wiki_revision_id, source_table_index, source_row_index
    )::bigint as visit_key,
    leader_key,
    visitor_country_key,
    host_country_key,
    start_date as start_date_key,
    end_date as end_date_key,
    duration_days,
    is_multilateral,
    is_transit,
    matched_in_gdelt,
    wiki_page_id,
    wiki_revision_id,
    start_date - cast({{ var('analysis_window_days') }} as integer) as pre_window_start,
    start_date - 1 as pre_window_end,
    end_date + 1 as post_window_start,
    end_date + cast({{ var('analysis_window_days') }} as integer) as post_window_end
from matched
