-- Newest version of every driver/vehicle assignment, including closed ones.
{{ latest_rows('staging', 'driver_vehicles', 'id', 'updated_at') }}
