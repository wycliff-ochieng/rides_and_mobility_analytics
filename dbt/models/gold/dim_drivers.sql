with drivers as (
    select * from {{ ref('slv_drivers') }}
),

current_assignment as (
    select *
    from {{ ref('slv_driver_vehicles') }}
    where assigned_to is null
),

vehicles as (
    select * from {{ ref('slv_vehicles') }}
),

current_city as (
    select driver_id, city as current_city
    from {{ ref('slv_driver_locations') }}
)

select
    d.id as driver_id,
    d.name,
    d.license_number,
    d.status,
    cc.current_city,
    ca.vehicle_id,
    v.make as vehicle_make,
    v.model as vehicle_model,
    v.year as vehicle_year,
    v.color as vehicle_color,
    v.license_plate,
    d.created_at,
    d.updated_at
from drivers d
left join current_assignment ca on ca.driver_id = d.id
left join vehicles v on v.id = ca.vehicle_id
left join current_city cc on cc.driver_id = d.id
