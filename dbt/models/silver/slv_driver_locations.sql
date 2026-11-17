-- One row per driver: the driver's current city position.
{{ latest_rows('staging', 'driver_locations_latest', 'driver_id', 'updated_at') }}
