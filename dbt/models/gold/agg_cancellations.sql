-- Why rides are cancelled, and how much of a city's cancellations each reason is.
with rides as (
    select * from {{ ref('fct_rides') }}
    where is_cancelled = 1
)

select
    pickup_city,
    cancelled_by,
    cancel_reason,
    count(*) as cancelled_rides,
    round(
        count(*) * 1.0 / sum(count(*)) over (partition by pickup_city),
        4
    ) as share_of_city_cancellations
from rides
group by 1, 2, 3
