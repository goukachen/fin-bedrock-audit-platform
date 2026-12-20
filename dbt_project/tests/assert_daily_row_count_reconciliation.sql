{#
  件数突合テスト：取込件数 = 正常件数 + 隔離件数 がすべての取込日で成立することを検査する。
  検証 Lambda によるデータ欠落・二重計上、および隔離データの集計漏れを検知する。
  取込元に存在しない日付の正常・隔離データ（孤立パーティション）も不整合として検出する。
#}
with raw_counts as (
    select partition_date, count(*) as source_row_count
    from {{ ref('stg_raw_transactions') }}
    group by partition_date
),

output_counts as (
    select partition_date, count(*) as output_row_count
    from (
        select partition_date from {{ ref('stg_transactions') }}
        union all
        select partition_date from {{ ref('stg_quarantined_transactions') }}
    ) as outputs
    group by partition_date
)

select
    coalesce(r.partition_date, o.partition_date) as partition_date,
    r.source_row_count,
    o.output_row_count
from raw_counts as r
full outer join output_counts as o on r.partition_date is not distinct from o.partition_date
where coalesce(r.source_row_count, 0) <> coalesce(o.output_row_count, 0)
