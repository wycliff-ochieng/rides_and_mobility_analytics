-- One row per ride: the quoted fare (written when the ride is priced).
{{ latest_rows('staging', 'fares', 'ride_id', 'updated_at') }}
