{#
  件数整合性テスト：口座リスクスコアの取引件数の合計が、取込日ごとに
  mart_transaction_risk_flags の取引件数と一致することを検査する（集計漏れ・二重計上の検知）。
#}
with flags as (
    select partition_date, count(*) as tx_count
    from {{ ref('mart_transaction_risk_flags') }}
    group by partition_date
),

scores as (
    select partition_date, sum(tx_count) as tx_count
    from {{ ref('mart_account_risk_scores') }}
    group by partition_date
)

select
    coalesce(f.partition_date, s.partition_date) as partition_date,
    f.tx_count as flag_tx_count,
    s.tx_count as score_tx_count
from flags as f
full outer join scores as s on f.partition_date = s.partition_date
where f.tx_count is null or s.tx_count is null or f.tx_count <> s.tx_count
