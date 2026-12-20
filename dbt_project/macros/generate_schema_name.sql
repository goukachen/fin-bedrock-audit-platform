{#
  カスタムスキーマ名（層名）からスキーマ名を決定する（既定動作の「<target_schema>_<custom>」連結を置き換える）。
  - DuckDB（ローカル）：層名をそのままスキーマ名とする（staging / marts）
  - Athena：Glue データベース名は AWS アカウント内で一意である必要があるため、
    target.schema（例: fin_bedrock_audit_dev）を接頭辞として付与する（例: fin_bedrock_audit_dev_marts）。
    出力先データベースは Terraform（analytics モジュール）で事前作成する
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema }}
    {%- elif target.type == 'athena' -%}
        {{ target.schema }}_{{ custom_schema_name | trim }}
    {%- else -%}
        {{ custom_schema_name | trim }}
    {%- endif -%}
{%- endmacro %}
