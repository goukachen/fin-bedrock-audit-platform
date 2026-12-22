{#
  直接アクセスの判定に使用するリソース名の接頭辞を返す。
  接頭辞が実行先の環境と異なると、機密データ・監査ログへの操作が未分類となり、正規の処理も除外されないまま構築が成功する。
  このため athena_audit では、監査ログバケット名（<接頭辞>-audit-logs-<アカウント ID>）と一致しない場合に失敗させる。
#}
{% macro audit_resource_prefix() -%}
    {%- set prefix = var('audit_resource_prefix') -%}
    {%- if target.name == 'athena_audit'
        and not env_var('DBT_ATHENA_AUDIT_BUCKET').startswith(prefix ~ '-audit-logs-') -%}
        {{ exceptions.raise_compiler_error(
            "変数 audit_resource_prefix（" ~ prefix ~ "）が DBT_ATHENA_AUDIT_BUCKET の環境と一致しません。"
            ~ "--vars で対象環境の接頭辞（<project_name>-<environment>）を指定してください。"
        ) }}
    {%- endif -%}
    {{ return(prefix) }}
{%- endmacro %}
