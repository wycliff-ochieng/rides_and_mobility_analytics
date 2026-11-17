with locations as (
    select * from {{ ref('slv_locations') }}
)

select
    id as location_id,
    address_line,
    city,
    state,
    zip_code,
    latitude,
    longitude,
    created_at,
    updated_at
from locations
