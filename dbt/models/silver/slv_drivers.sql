-- Newest version of every driver (status changes over time).
{{ latest_rows('staging', 'drivers', 'id', 'updated_at') }}
