{{ config(materialized='table', alias='dim_country') }}

with reference as (
    select
        iso3_code,
        country_name,
        fips_code,
        cameo_code,
        region
    from {{ source('warehouse_staging', 'stg_country_reference') }}
), numbered as (
    select
        row_number() over (order by iso3_code)::integer as country_key,
        country_name,
        iso3_code,
        fips_code,
        cameo_code,
        region
    from reference
)
select * from numbered
