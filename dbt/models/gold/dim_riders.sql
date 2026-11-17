with riders as (
    select * from {{ ref('slv_riders') }}
)

select
    id as rider_id,
    name,
    email,
    phone,
    created_at,
    updated_at
from riders
