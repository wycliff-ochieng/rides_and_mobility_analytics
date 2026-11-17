with vehicles as (
    select * from {{ ref('slv_vehicles') }}
)

select
    id as vehicle_id,
    make,
    model,
    year,
    color,
    license_plate,
    created_at,
    updated_at
from vehicles
