{{ config(materialized='view', alias='v_visit') }}

select
    visit.visit_key,
    leader.leader_id,
    leader.leader_name,
    leader.position_title,
    visitor.iso3_code as visitor_iso3,
    visitor.country_name as visitor_country_name,
    host.iso3_code as host_iso3,
    host.country_name as host_country_name,
    visit.start_date_key as start_date,
    visit.end_date_key as end_date,
    visit.duration_days,
    visit.is_multilateral,
    visit.is_transit,
    visit.matched_in_gdelt,
    visit.pre_window_start,
    visit.pre_window_end,
    visit.post_window_start,
    visit.post_window_end,
    visit.wiki_page_id,
    visit.wiki_revision_id
from {{ ref('fact_visit') }} as visit
join {{ ref('dim_leader') }} as leader on leader.leader_key = visit.leader_key
join {{ ref('dim_country') }} as visitor on visitor.country_key = visit.visitor_country_key
join {{ ref('dim_country') }} as host on host.country_key = visit.host_country_key
