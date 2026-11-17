-- Newest version of every location.
{{ latest_rows('staging', 'locations', 'id', 'updated_at') }}
