{#
  要確認件数のベースライン予測モデル（取込パーティション日付単位）。
  日次の要確認取引件数（flagged_count）について、直前 risk_history_window 取込日の平均を予測値、
  標本標準偏差を通常の変動幅とし、実績との偏差から異常日を判定する。
  - is_anomalous：直前の履歴が risk_history_min_days 日以上あり、|偏差| が標準偏差の 2 倍を超える
    （標準偏差 0 の場合は偏差が 0 以外）場合に真。履歴不足の日は偽とする
  - next_day_forecast_flagged_count：当日を含む直近 risk_history_window 取込日の平均（翌取込日の予測値）
  予測は単純な移動平均であり、季節性・傾向は考慮しない。
#}
{% set window_rows = var('risk_history_window') | int %}
with daily as (
    select
        partition_date,
        flagged_count
    from {{ ref('mart_daily_compliance_summary') }}
),

high_risk_accounts as (
    select
        partition_date,
        count(*) as high_risk_account_count
    from {{ ref('mart_account_risk_scores') }}
    where risk_level = 'high'
    group by partition_date
),

with_baseline as (
    select
        partition_date,
        flagged_count,
        count(*) over (
            order by partition_date
            rows between {{ window_rows }} preceding and 1 preceding
        ) as history_days,
        avg(cast(flagged_count as double)) over (
            order by partition_date
            rows between {{ window_rows }} preceding and 1 preceding
        ) as baseline_flagged_count,
        stddev_samp(cast(flagged_count as double)) over (
            order by partition_date
            rows between {{ window_rows }} preceding and 1 preceding
        ) as baseline_stddev,
        avg(cast(flagged_count as double)) over (
            order by partition_date
            rows between {{ window_rows - 1 }} preceding and current row
        ) as next_day_forecast_flagged_count
    from daily
)

select
    b.partition_date,
    b.flagged_count,
    b.history_days,
    b.baseline_flagged_count,
    b.baseline_stddev,
    cast(b.flagged_count as double) - b.baseline_flagged_count as deviation,
    coalesce(
        b.history_days >= {{ var('risk_history_min_days') }}
        and case
            when b.baseline_stddev = 0
                then cast(b.flagged_count as double) <> b.baseline_flagged_count
            else abs(cast(b.flagged_count as double) - b.baseline_flagged_count)
                > 2 * b.baseline_stddev
        end,
        false
    ) as is_anomalous,
    b.next_day_forecast_flagged_count,
    coalesce(h.high_risk_account_count, 0) as high_risk_account_count
from with_baseline as b
left join high_risk_accounts as h on b.partition_date = h.partition_date
