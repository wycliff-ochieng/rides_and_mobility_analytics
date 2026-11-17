{#
    "Not negative" for money columns: empty values are allowed, negatives are not.
#}
{% test not_negative(model, column_name) %}
select *
from {{ model }}
where {{ column_name }} < 0
{% endtest %}
