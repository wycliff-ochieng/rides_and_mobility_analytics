-- One row per driver: workload, realised earnings and rider ratings.
with rides as (
    select * from {{ ref('fct_rides') }}
)

select
    driver_id,
    count(*) as assigned_rides,
    sum(is_completed) as completed_rides,
    sum(is_cancelled) as cancelled_rides,
    sum(case when is_completed = 1
             then coalesce(captured_amount, 0) + coalesce(tip_amount, 0)
             else 0 end) as gross_earnings,
    round(avg(rating_for_driver), 3) as avg_rating,
    count(rating_for_driver) as ratings_received
from rides
where driver_id is not null
group by driver_id
