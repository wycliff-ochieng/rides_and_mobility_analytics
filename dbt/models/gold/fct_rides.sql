with rides as (
    select * from {{ ref('slv_rides') }}
),

fares as (
    select * from {{ ref('slv_fares') }}
),

payments as (
    select
        ride_id,
        count(*) as payment_attempts,
        max(case when payment_status = 'captured' then amount end) as captured_amount,
        max(case when payment_status = 'captured' then tip_amount end) as tip_amount,
        max(case when payment_status = 'refunded' then amount end) as refunded_amount,
        min(case when payment_status = 'captured' then transaction_time end) as paid_at,
        max(case when payment_status = 'failed' then failure_reason end) as last_failure_reason
    from {{ ref('slv_payments') }}
    group by ride_id
),

ratings as (
    select
        ride_id,
        rating_for_driver,
        created_at as rated_at
    from {{ ref('slv_ride_ratings') }}
),

locations as (
    select id, city from {{ ref('slv_locations') }}
)

select
    r.id as ride_id,
    r.rider_id,
    r.driver_id,
    r.vehicle_id,
    r.pickup_location_id,
    r.dropoff_location_id,
    pickup.city as pickup_city,
    dropoff.city as dropoff_city,
    cast(r.requested_at as date) as requested_date,
    extract(hour from r.requested_at) as requested_hour,

    r.status,
    r.requested_at,
    r.accepted_at,
    r.start_time,
    r.end_time,
    {{ seconds_between('r.requested_at', 'r.accepted_at') }} as seconds_to_accept,
    {{ seconds_between('r.accepted_at', 'r.start_time') }} as seconds_to_start,
    {{ seconds_between('r.start_time', 'r.end_time') }} as ride_seconds,
    r.distance_miles,
    r.cancel_reason,
    r.cancelled_by,

    f.total_fare as quoted_total,
    f.surge_multiplier,
    p.payment_attempts,
    p.captured_amount,
    p.tip_amount,
    p.refunded_amount,
    p.paid_at,
    p.last_failure_reason,
    rt.rating_for_driver,
    rt.rated_at,

    case when r.status = 'completed' then 1 else 0 end as is_completed,
    case when r.status = 'cancelled' then 1 else 0 end as is_cancelled,
    case when p.captured_amount is not null then 1 else 0 end as is_paid
from rides r
left join fares f on f.ride_id = r.id
left join payments p on p.ride_id = r.id
left join ratings rt on rt.ride_id = r.id
left join locations pickup on pickup.id = r.pickup_location_id
left join locations dropoff on dropoff.id = r.dropoff_location_id
