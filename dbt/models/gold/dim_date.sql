{{ config(materialized='table', alias='dim_date') }}

select
    date_value::date as date_key,
    year(date_value::date) as year,
    month(date_value::date) as month,
    week(date_value::date) as week,
    day(date_value::date) as day
from generate_series(
    cast('{{ var("analysis_start_date") }}' as date) - cast({{ var('analysis_window_days') }} as integer),
    cast('{{ var("analysis_end_date") }}' as date) + cast({{ var('analysis_window_days') }} as integer),
    interval 1 day
) as generated(date_value)
