-- Grain: one row per payment attempt, so retries and card failures stay visible.
with payments as (
    select * from {{ ref('slv_payments') }}
)

select
    id as payment_attempt_id,
    ride_id,
    row_number() over (
        partition by ride_id order by transaction_time, id
    ) as attempt_number,
    amount,
    tip_amount,
    payment_method,
    payment_status,
    transaction_time,
    idempotency_key,
    failure_reason
from payments
