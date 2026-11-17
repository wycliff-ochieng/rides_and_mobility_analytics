-- One row per payment attempt; retries keep earlier attempts.
{{ latest_rows('staging', 'payments', 'id', 'updated_at') }}
