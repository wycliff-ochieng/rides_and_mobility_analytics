-- Daily supply/demand and revenue by pickup city.
with rides as (
    select * from {{ ref('fct_rides') }}
)

select
    requested_date,
    pickup_city,
    count(*) as requested_rides,
    sum(is_completed) as completed_rides,
    sum(is_cancelled) as cancelled_rides,
    sum(case when is_completed = 1
             then coalesce(captured_amount, 0) + coalesce(tip_amount, 0)
             else 0 end) as gross_revenue,
    round(avg(case when is_completed = 1 then captured_amount end), 2) as avg_captured_fare,
    round(sum(is_completed) * 1.0 / nullif(count(*), 0), 4) as completion_rate
from rides
group by 1, 2
