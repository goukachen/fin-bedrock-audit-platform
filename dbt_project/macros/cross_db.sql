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
    regexp_matches({{ expr }}, '{{ pattern | replace("'", "''") }}')
{%- endmacro %}

{% macro athena__regexp_contains(expr, pattern) -%}
    regexp_like({{ expr }}, '{{ pattern | replace("'", "''") }}')
{%- endmacro %}

{#
  タイムゾーン付き日時を出力列として確定する。
  Athena（Hive メタストア）はビュー・テーブルの列型に timestamp with time zone を保持できないため、
  UTC に変換したタイムゾーンなし timestamp として出力する。DuckDB はそのまま出力する。
#}
{% macro timestamptz_output_column(expr) -%}
    {{ return(adapter.dispatch('timestamptz_output_column')(expr)) }}
{%- endmacro %}

{% macro default__timestamptz_output_column(expr) -%}
    {{ expr }}
{%- endmacro %}

{% macro athena__timestamptz_output_column(expr) -%}
    {{ timestamptz_to_local(expr, 'UTC') }}
{%- endmacro %}

{#
  タイムゾーン付き日時を指定タイムゾーンの壁時計時刻（タイムゾーンなし timestamp）へ変換する。
  Athena では timestamp with time zone を timestamp へ cast すると UTC 換算の時刻になるため、
  指定タイムゾーンで文字列化してから timestamp へ変換し、現地時刻を保持する。
#}
{% macro timestamptz_to_local(expr, zone) -%}
    {{ return(adapter.dispatch('timestamptz_to_local')(expr, zone)) }}
{%- endmacro %}

{% macro default__timestamptz_to_local(expr, zone) -%}
    cast({{ expr }} at time zone '{{ zone }}' as timestamp)
{%- endmacro %}

{% macro athena__timestamptz_to_local(expr, zone) -%}
    cast(format_datetime({{ expr }} at time zone '{{ zone }}', 'yyyy-MM-dd HH:mm:ss.SSS') as timestamp)
{%- endmacro %}

{# 区切り文字で文字列を分割し配列へ変換する（DuckDB は string_split、Athena は split） #}
{% macro split_to_array(expr, delimiter) -%}
    {{ return(adapter.dispatch('split_to_array')(expr, delimiter)) }}
{%- endmacro %}

{% macro default__split_to_array(expr, delimiter) -%}
    string_split({{ expr }}, '{{ delimiter | replace("'", "''") }}')
{%- endmacro %}

{% macro athena__split_to_array(expr, delimiter) -%}
    split({{ expr }}, '{{ delimiter | replace("'", "''") }}')
{%- endmacro %}

{# JSON 文字列の最上位から文字列値を取り出す（項目がない場合は NULL） #}
{% macro json_string_value(expr, key) -%}
    {{ return(adapter.dispatch('json_string_value')(expr, key)) }}
{%- endmacro %}

{% macro default__json_string_value(expr, key) -%}
    json_extract_string({{ expr }}, '$.{{ key }}')
{%- endmacro %}

{% macro athena__json_string_value(expr, key) -%}
    json_extract_scalar({{ expr }}, '$.{{ key }}')
{%- endmacro %}

{#
  照会ツールの実行記録（構造体の配列）を行へ展開し、t.name・t.status などで参照できるようにする。
  Athena（Trino）の unnest は構造体の各項目を個別の列へ展開するのに対し、
  DuckDB は構造体のまま 1 列として返すため、別名の付け方を切り替える。
#}
{% macro unnest_tool_calls(expr) -%}
    {{ return(adapter.dispatch('unnest_tool_calls')(expr)) }}
{%- endmacro %}

{% macro default__unnest_tool_calls(expr) -%}
    unnest({{ expr }}) as x (t)
{%- endmacro %}

{% macro athena__unnest_tool_calls(expr) -%}
    unnest({{ expr }}) as t (name, arguments, status, row_count, query_execution_ids)
{%- endmacro %}

{# CloudTrail の配信日パーティションを直近の日数に限定する条件式（ローカルは全件を対象とする） #}
{% macro recent_cloudtrail_partitions() -%}
    {{ return(adapter.dispatch('recent_cloudtrail_partitions')()) }}
{%- endmacro %}

{% macro default__recent_cloudtrail_partitions() -%}
    true
{%- endmacro %}

{% macro athena__recent_cloudtrail_partitions() -%}
    dt >= date_format(current_date - interval '{{ var("cloudtrail_lookback_days") }}' day, '%Y/%m/%d')
{%- endmacro %}

{# CloudTrail の対象リソース一覧（構造体の配列）から ARN を取り出し、空白区切りの文字列へ連結する #}
{% macro resource_arns_text(expr) -%}
    {{ return(adapter.dispatch('resource_arns_text')(expr)) }}
{%- endmacro %}

{% macro default__resource_arns_text(expr) -%}
    array_to_string([r.arn for r in {{ expr }}], ' ')
{%- endmacro %}

{% macro athena__resource_arns_text(expr) -%}
    array_join(transform({{ expr }}, r -> r.arn), ' ')
{%- endmacro %}

{# 配列の要素数（NULL の場合は 0） #}
{% macro array_size(expr) -%}
    {{ return(adapter.dispatch('array_size')(expr)) }}
{%- endmacro %}

{% macro default__array_size(expr) -%}
    coalesce(len({{ expr }}), 0)
{%- endmacro %}

{% macro athena__array_size(expr) -%}
    coalesce(cardinality({{ expr }}), 0)
{%- endmacro %}
