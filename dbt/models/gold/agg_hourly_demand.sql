-- Demand and surge by city and hour of day.
with rides as (
    select * from {{ ref('fct_rides') }}
)

select
    requested_date,
    requested_hour,
    pickup_city,
    count(*) as requested_rides,
    sum(is_completed) as completed_rides,
    round(avg(surge_multiplier), 3) as avg_surge_multiplier
from rides
group by 1, 2, 3
