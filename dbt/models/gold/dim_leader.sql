{{ config(materialized='table', alias='dim_leader') }}

with latest_statements as (
    select *
    from {{ source('warehouse_staging', 'stg_leader') }}
    qualify row_number() over (
        partition by leader_qid, statement_uri
        order by collection_id desc, loaded_at desc
    ) = 1
)
select
    row_number() over (order by office.leader_qid, office.valid_from, office.statement_uri)::integer as leader_key,
    office.leader_qid as leader_id,
    office.leader_name,
    office.position_title,
    country.country_key as represented_country_key,
    office.valid_from,
    office.valid_to
from latest_statements as office
join {{ ref('dim_country') }} as country
  on country.iso3_code = office.represented_country_iso3
