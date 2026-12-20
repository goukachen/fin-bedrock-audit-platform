{#
  カスタムスキーマ名をそのまま使用する（既定動作の「<target_schema>_<custom>」連結を行わない）。
  staging / marts の層名がそのままスキーマ名となり、Athena 移行時の対応関係を明確にする。
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema }}
    {%- else -%}
        {{ custom_schema_name | trim }}
    {%- endif -%}
{%- endmacro %}
