-- Newest version of every vehicle.
{{ latest_rows('staging', 'vehicles', 'id', 'updated_at') }}
