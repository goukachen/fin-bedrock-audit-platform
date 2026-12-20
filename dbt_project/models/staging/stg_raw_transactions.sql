{#
  取込元 CSV の staging モデル（件数突合用）。
  ファイル名の日付（YYYYMMDD）から、検証 Lambda と同じ規則でパーティション日付を導出する。
  日付を含まないファイル名の場合は NULL とし（Lambda の dt=unknown に相当）、
  partition_date の not_null テストで検知する。
  ファイルパスの取得・日付変換はアダプター差異を macros/cross_db.sql で吸収する
  （Athena では raw バケットに同居する監査メモ CSV をパスで除外する）。
#}
with source as (
    select
        *,
        {{ source_file_path() }} as source_file
    from {{ source('mock_source', 'raw_transactions') }}
    where {{ is_transaction_source_file(source_file_path()) }}
),

with_file_date as (
    select
        *,
        nullif(regexp_extract(source_file, 'daily_transactions_(\d{8})', 1), '') as file_date_text
    from source
)

select
    tx_id,
    file_date_text,
    {{ parse_yyyymmdd('file_date_text') }} as partition_date,
    source_file
from with_file_date
