-- Every ride that exists in staging must appear exactly once in the fact table.
with staged as (
    select count(distinct id) as staged_rides
    from {{ source('staging', 'rides') }}
),

fact as (
    select count(*) as fact_rides
    from {{ ref('fct_rides') }}
)

select *
from staged, fact
where staged_rides <> fact_rides
