{{ config(materialized='table', alias='dim_event_type') }}

with source_codes as (
    select
        CAMEOEVENTCODE::varchar as cameo_code,
        EVENTDESCRIPTION::varchar as event_description,
        left(CAMEOEVENTCODE::varchar, 2) as root_code
    from read_csv(
        '{{ var("cameo_eventcodes_file") }}',
        delim = '\t',
        header = true,
        columns = {
            'CAMEOEVENTCODE': 'VARCHAR',
            'EVENTDESCRIPTION': 'VARCHAR'
        }
    )
    where regexp_full_match(CAMEOEVENTCODE::varchar, '[0-9]{2,4}')
), typed_codes as (
    select
        cameo_code,
        event_description,
        root_code,
        case
            when cast(root_code as integer) between 1 and 5 then 1
            when cast(root_code as integer) between 6 and 9 then 2
            when cast(root_code as integer) between 10 and 14 then 3
            else 4
        end as quad_class
    from source_codes
)
select
    row_number() over (order by cast(cameo_code as integer), cameo_code)::integer as event_type_key,
    cameo_code,
    event_description,
    root_code,
    quad_class,
    quad_class in (1, 2) as is_cooperative
from typed_codes
