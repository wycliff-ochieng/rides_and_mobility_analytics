-- The daily aggregate must have exactly one row per (date, city).
select
    requested_date,
    pickup_city,
    count(*) as rows_in_grain
from {{ ref('agg_daily_rides') }}
group by 1, 2
having count(*) > 1
