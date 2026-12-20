{#
  取引単位のリスクフラグ付与モデル。
  判定閾値は dbt_project.yml の vars で管理し、ルール変更時の差分を明確にする。
  - 高額取引：金額が high_value_threshold_jpy 以上
  - 深夜帯取引：JST の時刻が late_night_start_hour_jst 以上 late_night_end_hour_jst 未満
    （開始 > 終了の場合は日付をまたぐ範囲として扱う。例：22〜5 時）
  - 頻回取引：同一口座・同一取引日（JST）の取引件数が frequent_tx_threshold_per_day 以上
  - 個人情報混入疑い：備考欄にカード番号形式（4-4-4-4 桁、区切りは任意）または
    携帯電話番号形式（070/080/090）の文字列を含む。取引 ID 等の数字列を誤検知しないよう、
    前後が数字でないことを条件とする
  既知の制約：全角数字、および 4-4-4-4 以外の桁構成（4-6-5 桁のカード等）は検知対象外。
#}
with transactions as (
    select * from {{ ref('stg_transactions') }}
),

account_daily as (
    select
        *,
        count(*) over (partition by account_id, transaction_date_jst) as account_daily_tx_count
    from transactions
),

flagged as (
    select
        tx_id,
        account_id,
        amount_jpy,
        merchant_name,
        transacted_at_jst,
        transaction_date_jst,
        partition_date,
        account_daily_tx_count,
        amount_jpy >= {{ var('high_value_threshold_jpy') }} as is_high_value,
        {% set start_hour = var('late_night_start_hour_jst') | int %}
        {% set end_hour = var('late_night_end_hour_jst') | int %}
        {% if start_hour < end_hour %}
        extract(hour from transacted_at_jst) >= {{ start_hour }}
            and extract(hour from transacted_at_jst) < {{ end_hour }}
        {% else %}
        extract(hour from transacted_at_jst) >= {{ start_hour }}
            or extract(hour from transacted_at_jst) < {{ end_hour }}
        {% endif %}
            as is_late_night,
        account_daily_tx_count >= {{ var('frequent_tx_threshold_per_day') }} as is_frequent_account,
        coalesce(
            {{ regexp_contains(
                'memo', '(^|[^0-9])[0-9]{4}[- ]?[0-9]{4}[- ]?[0-9]{4}[- ]?[0-9]{4}([^0-9]|$)'
            ) }}
            or {{ regexp_contains('memo', '(^|[^0-9])0[789]0-?[0-9]{4}-?[0-9]{4}([^0-9]|$)') }},
            false
        ) as is_pii_suspected
    from account_daily
)

select
    *,
    cast(is_high_value as integer)
        + cast(is_late_night as integer)
        + cast(is_frequent_account as integer)
        + cast(is_pii_suspected as integer) as risk_flag_count,
    (is_high_value or is_late_night or is_frequent_account or is_pii_suspected) as is_flagged
from flagged
