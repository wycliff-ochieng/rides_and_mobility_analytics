-- Newest version of every ride (staging holds one row per extracted batch).
{{ latest_rows('staging', 'rides', 'id', 'updated_at') }}
