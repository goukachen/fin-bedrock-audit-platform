{#
  DuckDB（ローカル検証）と Athena（Trino エンジン）で構文が異なる関数の差異を吸収するマクロ群。
  adapter.dispatch により、Athena 実行時は athena__ 版、それ以外（DuckDB）は default__ 版が展開される。
  モデル側は本マクロのみを呼び出し、アダプター固有の関数を直接記述しない。
#}

{# 取込元ファイルのパス（DuckDB は read_csv の filename 列、Athena は疑似列 "$path"） #}
{% macro source_file_path() -%}
    {{ return(adapter.dispatch('source_file_path')()) }}
{%- endmacro %}

{% macro default__source_file_path() -%}
    filename
{%- endmacro %}

{% macro athena__source_file_path() -%}
    "$path"
{%- endmacro %}

{#
  取引 CSV のみを対象とする条件式。
  ローカルは read_csv のファイル名パターンで絞り込み済みのため常に真とし、
  Athena は監査メモ CSV が同一バケットに配置されるためパスで絞り込む
#}
{% macro is_transaction_source_file(path_expr) -%}
    {{ return(adapter.dispatch('is_transaction_source_file')(path_expr)) }}
{%- endmacro %}

{% macro default__is_transaction_source_file(path_expr) -%}
    true
{%- endmacro %}

{% macro athena__is_transaction_source_file(path_expr) -%}
    regexp_like({{ path_expr }}, '/daily_transactions_[^/]*\.csv$')
{%- endmacro %}

{# YYYYMMDD 形式の文字列を日付へ変換する（解釈できない場合は NULL） #}
{% macro parse_yyyymmdd(expr) -%}
    {{ return(adapter.dispatch('parse_yyyymmdd')(expr)) }}
{%- endmacro %}

{% macro default__parse_yyyymmdd(expr) -%}
    cast(try_strptime({{ expr }}, '%Y%m%d') as date)
{%- endmacro %}

{% macro athena__parse_yyyymmdd(expr) -%}
    try(cast(date_parse({{ expr }}, '%Y%m%d') as date))
{%- endmacro %}

{# タイムゾーン付き ISO 8601 文字列（例: 2026-12-08T04:40:28+09:00）をタイムゾーン付き日時へ変換する #}
{% macro iso8601_to_timestamptz(expr) -%}
    {{ return(adapter.dispatch('iso8601_to_timestamptz')(expr)) }}
{%- endmacro %}

{% macro default__iso8601_to_timestamptz(expr) -%}
    cast({{ expr }} as timestamptz)
{%- endmacro %}

{% macro athena__iso8601_to_timestamptz(expr) -%}
    from_iso8601_timestamp({{ expr }})
{%- endmacro %}

{# 文字列が正規表現に一致するかを判定する（DuckDB は regexp_matches、Athena は regexp_like） #}
{% macro regexp_contains(expr, pattern) -%}
    {{ return(adapter.dispatch('regexp_contains')(expr, pattern)) }}
{%- endmacro %}

{% macro default__regexp_contains(expr, pattern) -%}
    regexp_matches({{ expr }}, '{{ pattern }}')
{%- endmacro %}

{% macro athena__regexp_contains(expr, pattern) -%}
    regexp_like({{ expr }}, '{{ pattern }}')
{%- endmacro %}
