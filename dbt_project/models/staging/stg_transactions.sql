{#
  検証済み取引の staging モデル。
  型を確定し、取引日時を JST に正規化したうえで判定に用いる日付・時刻列を付与する。
#}
with source as (
    select * from {{ source('local_lake', 'transactions') }}
)

select
    tx_id,
    account_id,
    cast(amount as bigint) as amount_jpy,
    currency,
    merchant_name,
    memo,
    cast(tx_date as timestamptz) as transacted_at,
    cast(cast(tx_date as timestamptz) at time zone 'Asia/Tokyo' as timestamp) as transacted_at_jst,
    cast(cast(cast(tx_date as timestamptz) at time zone 'Asia/Tokyo' as timestamp) as date)
        as transaction_date_jst,
    try_cast(dt as date) as partition_date
from source
