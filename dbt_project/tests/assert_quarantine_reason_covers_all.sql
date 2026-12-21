{#
  日付単位の整合性テスト：日付を解釈できる隔離取引の件数と隔離理由別集計の件数が矛盾しないことを検査する。
  日付ごとに「理由別件数の最大値 ≦ 隔離件数 ≦ 理由別件数の合計」が成立しない場合、
  または一方にのみ存在する日付を不整合として検出する（取引単位の計上漏れまでは保証しない）。
#}
with quarantined as (
    select partition_date, count(*) as quarantined_count
    from {{ ref('stg_quarantined_transactions') }}
    where partition_date is not null
    group by partition_date
),

reason_summary as (
    select
        partition_date,
        max(quarantined_count) as max_reason_count,
        sum(quarantined_count) as total_reason_count
    from {{ ref('mart_quarantine_reason_summary') }}
    group by partition_date
)

select
    coalesce(q.partition_date, s.partition_date) as partition_date,
    q.quarantined_count,
    s.max_reason_count,
    s.total_reason_count
from quarantined as q
full outer join reason_summary as s on q.partition_date = s.partition_date
where q.quarantined_count is null
    or s.total_reason_count is null
    or s.max_reason_count > q.quarantined_count
    or s.total_reason_count < q.quarantined_count
