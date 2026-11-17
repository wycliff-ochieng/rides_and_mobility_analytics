{#
    Staging is append-only: every reload of a changed row adds a new version.
    This macro keeps the newest version per key. `_rn` is a technical column,
    kept so the dedupe can be audited from silver.
#}
{% macro latest_rows(source_name, table_name, key, order_by) %}
select * from (
    select
        *,
        row_number() over (partition by {{ key }} order by {{ order_by }} desc) as _rn
    from {{ source(source_name, table_name) }}
) ranked
where _rn = 1
{% endmacro %}
