-- Staging mirror of the OLTP tables, loaded by COPY from S3 bronze.
-- Column order here must match pipeline/spec.py.
-- Enum columns are widened to varchar: the warehouse does not own the OLTP types.

CREATE SCHEMA IF NOT EXISTS staging;

CREATE TABLE IF NOT EXISTS staging.locations (
    id bigint,
    address_line varchar(255),
    city varchar(64),
    state varchar(8),
    zip_code varchar(16),
    latitude numeric,
    longitude numeric,
    created_at timestamptz,
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.riders (
    id bigint,
    name varchar(120),
    email varchar(255),
    phone varchar(32),
    created_at timestamptz,
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.drivers (
    id bigint,
    name varchar(120),
    license_number varchar(64),
    status varchar(32),
    created_at timestamptz,
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.vehicles (
    id bigint,
    make varchar(64),
    model varchar(64),
    year smallint,
    color varchar(32),
    license_plate varchar(32),
    created_at timestamptz,
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.driver_vehicles (
    id bigint,
    driver_id bigint,
    vehicle_id bigint,
    assigned_from timestamptz,
    assigned_to timestamptz,
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.driver_locations_latest (
    driver_id bigint,
    location_id bigint,
    city varchar(64),
    latitude numeric,
    longitude numeric,
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.rides (
    id bigint,
    rider_id bigint,
    driver_id bigint,
    vehicle_id bigint,
    pickup_location_id bigint,
    dropoff_location_id bigint,
    requested_at timestamptz,
    accepted_at timestamptz,
    start_time timestamptz,
    end_time timestamptz,
    status varchar(32),
    distance_miles numeric,
    cancel_reason varchar(64),
    cancelled_by varchar(16),
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.ride_status_history (
    id bigint,
    ride_id bigint,
    status varchar(32),
    changed_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.fares (
    id bigint,
    ride_id bigint,
    base_fare numeric,
    distance_fare numeric,
    time_fare numeric,
    surge_multiplier numeric,
    total_fare numeric,
    computed_at timestamptz,
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.payments (
    id bigint,
    ride_id bigint,
    amount numeric,
    tip_amount numeric,
    payment_method varchar(32),
    payment_status varchar(32),
    transaction_time timestamptz,
    idempotency_key varchar(128),
    failure_reason varchar(64),
    updated_at timestamptz
);

CREATE TABLE IF NOT EXISTS staging.ride_ratings (
    id bigint,
    ride_id bigint,
    rider_id bigint,
    driver_id bigint,
    rating_for_driver smallint,
    created_at timestamptz
);

-- One row per bronze object that has been loaded, so a retried run does not
-- load the same file twice.
CREATE TABLE IF NOT EXISTS staging._load_log (
    s3_key varchar(1024) NOT NULL PRIMARY KEY,
    table_name varchar(64) NOT NULL,
    row_count bigint NOT NULL,
    loaded_at timestamptz NOT NULL DEFAULT now()
);
