{#
  隔離取引の staging モデル。
  隔離レコードは形式不正を含むため型変換を行わず、原文のまま文字列として保持する。
  取引先名・備考は監査集計に不要であり、備考には個人情報が含まれ得るため意図的に除外する。
#}
with source as (
    select * from {{ source('local_lake', 'quarantine') }}
)

select
    tx_id,
    tx_date as tx_date_raw,
    account_id,
    amount as amount_raw,
    currency,
    quarantine_reason,
    try_cast(dt as date) as partition_date
from source
