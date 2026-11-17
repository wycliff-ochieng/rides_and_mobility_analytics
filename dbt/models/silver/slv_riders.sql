-- Newest version of every rider.
{{ latest_rows('staging', 'riders', 'id', 'updated_at') }}
