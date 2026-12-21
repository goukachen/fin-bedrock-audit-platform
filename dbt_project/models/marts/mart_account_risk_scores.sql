{#
  口座リスクスコアモデル（取込パーティション日付 × 口座 ID）。
  要確認口座の優先順位付けを目的とした 0〜100 点の指標であり、不正の確定を意味しない。
  配点・閾値は dbt_project.yml の vars で管理する。
  - リスクフラグ点：当日に高額・深夜帯・頻回・個人情報混入疑いの取引が 1 件以上あれば各配点を加算
  - 金額乖離点：当日の合計金額の、同一口座の直前 risk_history_window 件の取込日（当該口座に
    取引があった日）における日次合計金額の平均・標本標準偏差に対する z スコアを、
    0〜risk_zscore_cap の範囲で線形に換算（上限 risk_points_amount_deviation_max 点）。
    履歴が risk_history_min_days 件未満、または標準偏差が 0 の場合は z スコアを NULL とし加点しない
  - 合計は 100 点を上限とし、risk_level_high_min 以上を high、risk_level_medium_min 以上を medium、
    それ未満を low とする
#}
{% set window_rows = var('risk_history_window') | int %}
with flags as (
    select * from {{ ref('mart_transaction_risk_flags') }}
),

account_daily as (
    select
        partition_date,
        account_id,
        count(*) as tx_count,
        sum(amount_jpy) as total_amount_jpy,
        count(*) filter (where is_high_value) as high_value_count,
        count(*) filter (where is_late_night) as late_night_count,
        count(*) filter (where is_frequent_account) as frequent_account_count,
        count(*) filter (where is_pii_suspected) as pii_suspected_count
    from flags
    group by partition_date, account_id
),

with_history as (
    select
        *,
        count(*) over (
            partition by account_id order by partition_date
            rows between {{ window_rows }} preceding and 1 preceding
        ) as history_days,
        avg(cast(total_amount_jpy as double)) over (
            partition by account_id order by partition_date
            rows between {{ window_rows }} preceding and 1 preceding
        ) as history_avg_amount_jpy,
        stddev_samp(cast(total_amount_jpy as double)) over (
            partition by account_id order by partition_date
            rows between {{ window_rows }} preceding and 1 preceding
        ) as history_stddev_amount_jpy
    from account_daily
),

scored as (
    select
        *,
        case
            when history_days >= {{ var('risk_history_min_days') }}
                and history_stddev_amount_jpy > 0
                then (cast(total_amount_jpy as double) - history_avg_amount_jpy)
                    / history_stddev_amount_jpy
        end as amount_zscore,
        cast(case when high_value_count > 0 then {{ var('risk_points_high_value') }} else 0 end
            as double) as high_value_points,
        cast(case when late_night_count > 0 then {{ var('risk_points_late_night') }} else 0 end
            as double) as late_night_points,
        cast(case
            when frequent_account_count > 0 then {{ var('risk_points_frequent_account') }} else 0
        end as double) as frequent_account_points,
        cast(case
            when pii_suspected_count > 0 then {{ var('risk_points_pii_suspected') }} else 0
        end as double) as pii_suspected_points
    from with_history
),

with_deviation as (
    select
        *,
        case
            when amount_zscore is null or amount_zscore <= 0 then cast(0 as double)
            else least(amount_zscore, cast({{ var('risk_zscore_cap') }} as double))
                / {{ var('risk_zscore_cap') }}
                * {{ var('risk_points_amount_deviation_max') }}
        end as amount_deviation_points
    from scored
),

totals as (
    select
        *,
        least(
            high_value_points + late_night_points + frequent_account_points
            + pii_suspected_points + amount_deviation_points,
            cast(100 as double)
        ) as risk_score
    from with_deviation
)

select
    partition_date,
    account_id,
    tx_count,
    total_amount_jpy,
    high_value_count,
    late_night_count,
    frequent_account_count,
    pii_suspected_count,
    history_days,
    history_avg_amount_jpy,
    history_stddev_amount_jpy,
    amount_zscore,
    high_value_points,
    late_night_points,
    frequent_account_points,
    pii_suspected_points,
    amount_deviation_points,
    risk_score,
    case
        when risk_score >= {{ var('risk_level_high_min') }} then 'high'
        when risk_score >= {{ var('risk_level_medium_min') }} then 'medium'
        else 'low'
    end as risk_level
from totals
