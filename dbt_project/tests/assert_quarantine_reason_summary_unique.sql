{#
  一意性テスト：mart_quarantine_reason_summary が取込パーティション日付 × 隔離理由の粒度で
  1 行ずつとなっていることを検査する（分解・集計処理の重複計上を検知する）。
#}
select
    partition_date,
    quarantine_reason,
    count(*) as row_count
from {{ ref('mart_quarantine_reason_summary') }}
group by partition_date, quarantine_reason
having count(*) > 1
