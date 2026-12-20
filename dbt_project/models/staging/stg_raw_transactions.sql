{#
  取込元 CSV の staging モデル（件数突合用）。
  ファイル名の日付（YYYYMMDD）から、検証 Lambda と同じ規則でパーティション日付を導出する。
  日付を含まないファイル名の場合は NULL とし（Lambda の dt=unknown に相当）、
  partition_date の not_null テストで検知する。
#}
with source as (
    select
        *,
        nullif(regexp_extract(filename, 'daily_transactions_(\d{8})', 1), '') as file_date_text
    from {{ source('mock_source', 'raw_transactions') }}
)

select
    tx_id,
    file_date_text,
    cast(try_strptime(file_date_text, '%Y%m%d') as date) as partition_date,
    filename as source_file
from source
