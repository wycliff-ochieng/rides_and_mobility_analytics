-- Append-only: every status change is its own event, nothing to dedupe.
select * from {{ source('staging', 'ride_status_history') }}
