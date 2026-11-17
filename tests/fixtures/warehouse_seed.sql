-- Deterministic warehouse fixture for CI.
--
-- Loaded into `staging.*` after pipeline/staging.sql so that `dbt build` runs
-- against data that exercises every branch the models care about:
--
--   ride 1  completed, paid once, tip, rated
--   ride 2  cancelled after acceptance, quoted fare but no payment
--   ride 3  still requested, quoted fare only (unfulfilled)
--   ride 4  completed, two failed attempts and no capture (uncollected)
--
-- Amounts are chosen so totals are easy to assert by hand:
--   quoted 20.00 + 15.00 + 12.50 + 25.00 = 72.50
--   captured 20.00, tips 4.00, refunded 0.00, gross revenue 24.00
--   requested 4, completed 2, cancelled 1 -> completion rate 0.5

insert into staging.locations
    (id, address_line, city, state, zip_code, latitude, longitude, created_at, updated_at)
values
    (1, '1 A St', 'New York', 'NY', '10001', 40.7000, -74.0000, '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00'),
    (2, '2 B St', 'New York', 'NY', '10002', 40.7200, -73.9900, '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00'),
    (3, '3 C St', 'Boston',   'MA', '02108', 42.3600, -71.0600, '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00');

insert into staging.riders (id, name, email, phone, created_at, updated_at)
values
    (1, 'Ada',   'ada@example.test',   '+15550001', '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00'),
    (2, 'Grace', 'grace@example.test', '+15550002', '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00');

insert into staging.drivers (id, name, license_number, status, created_at, updated_at)
values
    (1, 'Turing', 'NY-0001', 'available', '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00'),
    (2, 'Hopper', 'NY-0002', 'on_trip',   '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00');

insert into staging.vehicles
    (id, make, model, year, color, license_plate, created_at, updated_at)
values
    (1, 'Toyota', 'Corolla', 2020, 'silver', 'NY-100', '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00'),
    (2, 'Honda',  'Civic',   2021, 'black',  'NY-200', '2026-01-01 00:00:00+00', '2026-01-01 00:00:00+00');

insert into staging.driver_vehicles
    (id, driver_id, vehicle_id, assigned_from, assigned_to, updated_at)
values
    (1, 1, 1, '2026-01-01 00:00:00+00', null, '2026-01-01 00:00:00+00'),
    (2, 2, 2, '2026-01-01 00:00:00+00', null, '2026-01-01 00:00:00+00');

insert into staging.driver_locations_latest
    (driver_id, location_id, city, latitude, longitude, updated_at)
values
    (1, 1, 'New York', 40.7000, -74.0000, '2026-03-02 07:50:00+00'),
    (2, 3, 'Boston',   42.3600, -71.0600, '2026-03-02 07:50:00+00');

insert into staging.rides
    (id, rider_id, driver_id, vehicle_id, pickup_location_id, dropoff_location_id,
     requested_at, accepted_at, start_time, end_time, status, distance_miles,
     cancel_reason, cancelled_by, updated_at)
values
    (1, 1, 1, 1, 1, 2,
     '2026-03-02 08:00:00+00', '2026-03-02 08:02:00+00', '2026-03-02 08:05:00+00',
     '2026-03-02 08:30:00+00', 'completed', 4.2, null, null, '2026-03-02 08:30:00+00'),
    (2, 2, 2, 2, 1, 2,
     '2026-03-02 09:00:00+00', '2026-03-02 09:03:00+00', null, null,
     'cancelled', 3.1, 'rider_cancelled', 'rider', '2026-03-02 09:10:00+00'),
    (3, 1, null, null, 3, 1,
     '2026-03-02 10:00:00+00', null, null, null,
     'requested', 6.4, null, null, '2026-03-02 10:00:00+00'),
    (4, 2, 2, 2, 2, 1,
     '2026-03-02 11:00:00+00', '2026-03-02 11:05:00+00', '2026-03-02 11:08:00+00',
     '2026-03-02 11:40:00+00', 'completed', 5.0, null, null, '2026-03-02 11:40:00+00');

insert into staging.ride_status_history (id, ride_id, status, changed_at)
values
    (1, 1, 'requested',   '2026-03-02 08:00:00+00'),
    (2, 1, 'accepted',    '2026-03-02 08:02:00+00'),
    (3, 1, 'in_progress', '2026-03-02 08:05:00+00'),
    (4, 1, 'completed',   '2026-03-02 08:30:00+00'),
    (5, 2, 'requested',   '2026-03-02 09:00:00+00'),
    (6, 2, 'accepted',    '2026-03-02 09:03:00+00'),
    (7, 2, 'cancelled',   '2026-03-02 09:10:00+00'),
    (8, 3, 'requested',   '2026-03-02 10:00:00+00'),
    (9, 4, 'requested',   '2026-03-02 11:00:00+00'),
    (10, 4, 'accepted',   '2026-03-02 11:05:00+00'),
    (11, 4, 'in_progress','2026-03-02 11:08:00+00'),
    (12, 4, 'completed',  '2026-03-02 11:40:00+00');

insert into staging.fares
    (id, ride_id, base_fare, distance_fare, time_fare, surge_multiplier, total_fare,
     computed_at, updated_at)
values
    (1, 1, 2.50, 10.50, 7.00, 1.00, 20.00, '2026-03-02 08:00:00+00', '2026-03-02 08:00:00+00'),
    (2, 2, 2.50,  7.75, 4.75, 1.00, 15.00, '2026-03-02 09:00:00+00', '2026-03-02 09:00:00+00'),
    (3, 3, 2.50, 16.00, 9.50, 1.50, 12.50, '2026-03-02 10:00:00+00', '2026-03-02 10:00:00+00'),
    (4, 4, 2.50, 12.50, 9.00, 1.25, 25.00, '2026-03-02 11:00:00+00', '2026-03-02 11:00:00+00');

insert into staging.payments
    (id, ride_id, amount, tip_amount, payment_method, payment_status, transaction_time,
     idempotency_key, failure_reason, updated_at)
values
    (1, 1, 20.00, 4.00, 'card', 'captured', '2026-03-02 08:31:00+00', 'ride-1-1', null, '2026-03-02 08:31:00+00'),
    (2, 4, 25.00, 0.00, 'card', 'failed',   '2026-03-02 11:41:00+00', 'ride-4-1', 'insufficient_funds', '2026-03-02 11:41:00+00'),
    (3, 4, 25.00, 0.00, 'card', 'failed',   '2026-03-02 11:43:00+00', 'ride-4-2', 'insufficient_funds', '2026-03-02 11:43:00+00');

insert into staging.ride_ratings
    (id, ride_id, rider_id, driver_id, rating_for_driver, created_at)
values
    (1, 1, 1, 1, 5, '2026-03-02 08:35:00+00'),
    (2, 4, 2, 2, 4, '2026-03-02 11:45:00+00');
