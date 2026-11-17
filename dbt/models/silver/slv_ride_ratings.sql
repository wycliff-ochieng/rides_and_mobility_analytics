-- Append-only: one rating per rated ride.
select * from {{ source('staging', 'ride_ratings') }}
