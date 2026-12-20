{#
  汎用テスト：対象列の値が正（0 より大きい）であることを検査する。
  NULL は対象外とし、欠損の検査は not_null テストで別途行う。
#}
{% test positive_value(model, column_name) %}
select {{ column_name }}
from {{ model }}
where {{ column_name }} is not null
  and {{ column_name }} <= 0
{% endtest %}
