{#
  整合性テスト：mart_daily_risk_forecast の予測値・異常判定が仕様どおりであることを検査する。
  期待値は mart_daily_compliance_summary から自己結合で独立に再計算し、次の行を返す。
  - history_days・baseline_flagged_count が直前 risk_history_window 取込日の件数・平均と一致しない
  - next_day_forecast_flagged_count が当日を含む直近 risk_history_window 取込日の平均と一致しない
  - 履歴が risk_history_min_days 日未満なのに is_anomalous が真
  - 履歴が十分な場合に is_anomalous が判定式（|偏差| > 標準偏差 × 2、標準偏差 0 の場合は
    偏差 ≠ 0）と一致しない
#}
{% set window_days = var('risk_history_window') | int %}
with summary as (
    select
        partition_date,
        cast(flagged_count as double) as flagged_count,
        row_number() over (order by partition_date) as day_no
    from {{ ref('mart_daily_compliance_summary') }}
),

expected as (
    select
        s.partition_date,
        count(case when h.day_no < s.day_no then 1 end) as expected_history_days,
        avg(case when h.day_no < s.day_no then h.flagged_count end) as expected_baseline,
        avg(case when h.day_no > s.day_no - {{ window_days }} then h.flagged_count end)
            as expected_next_day
    from summary as s
    inner join summary as h
        on h.day_no between s.day_no - {{ window_days }} and s.day_no
    group by s.partition_date
)

select f.partition_date
from {{ ref('mart_daily_risk_forecast') }} as f
left join expected as e on f.partition_date = e.partition_date
where
    e.partition_date is null
    or f.history_days <> e.expected_history_days
    or abs(coalesce(f.baseline_flagged_count, -1) - coalesce(e.expected_baseline, -1)) > 1e-9
    or abs(f.next_day_forecast_flagged_count - e.expected_next_day) > 1e-9
    or (f.history_days < {{ var('risk_history_min_days') }} and f.is_anomalous)
    or (
        f.history_days >= {{ var('risk_history_min_days') }}
        and f.is_anomalous <> (
            case
                when f.baseline_stddev = 0 then f.deviation <> 0
                else abs(f.deviation) > 2 * f.baseline_stddev
            end
        )
    )
