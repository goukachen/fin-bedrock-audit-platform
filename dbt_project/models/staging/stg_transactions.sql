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
    {{ timestamptz_output_column(iso8601_to_timestamptz('tx_date')) }} as transacted_at,
    {{ timestamptz_to_local(iso8601_to_timestamptz('tx_date'), 'Asia/Tokyo') }}
        as transacted_at_jst,
    cast(
        {{ timestamptz_to_local(iso8601_to_timestamptz('tx_date'), 'Asia/Tokyo') }} as date
    ) as transaction_date_jst,
    try_cast(dt as date) as partition_date
from source
