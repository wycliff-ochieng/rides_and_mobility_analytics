{#
    Interval arithmetic is dialect specific: Redshift has datediff, Postgres
    needs extract(epoch ...). Keeping it in one macro means the models stay
    readable and the warehouse can be swapped later.
#}
{% macro seconds_between(start_col, end_col) -%}
    {%- if target.type == 'redshift' -%}
        datediff(second, {{ start_col }}, {{ end_col }})
    {%- else -%}
        extract(epoch from ({{ end_col }} - {{ start_col }}))
    {%- endif -%}
{%- endmacro %}
