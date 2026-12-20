{#
  日次コンプライアンス集計モデル（取込パーティション日付単位）。
  取込件数・正常件数・隔離件数を並べて保持し、件数突合テストの対象とする。
  隔離データは集計（金額・リスクフラグ）から除外されるため、隔離率を併記して監査網羅性を確認できるようにする。
#}
with raw_counts as (
    select partition_date, count(*) as source_row_count
    from {{ ref('stg_raw_transactions') }}
    group by partition_date
),

quarantine_counts as (
    select partition_date, count(*) as quarantined_count
    from {{ ref('stg_quarantined_transactions') }}
    group by partition_date
),

processed as (
    select
        partition_date,
        count(*) as processed_count,
        sum(amount_jpy) as total_amount_jpy,
        count(*) filter (where is_high_value) as high_value_count,
        count(*) filter (where is_late_night) as late_night_count,
        count(distinct account_id) filter (where is_frequent_account) as frequent_account_count,
        count(*) filter (where is_pii_suspected) as pii_suspected_count,
        count(*) filter (where is_flagged) as flagged_count
    from {{ ref('mart_transaction_risk_flags') }}
    group by partition_date
)

select
    r.partition_date,
    r.source_row_count,
    coalesce(p.processed_count, 0) as processed_count,
    coalesce(q.quarantined_count, 0) as quarantined_count,
    -- Athena（Trino）では整数同士の除算が切り捨てとなるため、倍精度へ変換してから除算する
    round(cast(coalesce(q.quarantined_count, 0) as double) / r.source_row_count, 4)
        as quarantine_rate,
    coalesce(p.total_amount_jpy, 0) as total_amount_jpy,
    coalesce(p.high_value_count, 0) as high_value_count,
    coalesce(p.late_night_count, 0) as late_night_count,
    coalesce(p.frequent_account_count, 0) as frequent_account_count,
    coalesce(p.pii_suspected_count, 0) as pii_suspected_count,
    coalesce(p.flagged_count, 0) as flagged_count
from raw_counts as r
left join processed as p on r.partition_date = p.partition_date
left join quarantine_counts as q on r.partition_date = q.partition_date
