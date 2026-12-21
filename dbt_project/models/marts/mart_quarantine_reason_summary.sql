{#
  隔離理由別の日次集計モデル（取込パーティション日付 × 隔離理由）。
  検証 Lambda は 1 件の隔離取引に複数の理由が該当した場合「 / 」区切りで出力するため、
  理由ごとに分解して集計する。このため理由別件数の合計は隔離件数（mart_daily_compliance_summary）を
  上回る場合がある。取引単位の隔離件数との対応は quarantined_tx_share（当該日の隔離取引に占める割合）で示す。
  パーティション日付を解釈できない隔離データ（dt=unknown）は日付単位の照会対象外のため除外する。
#}
with quarantined as (
    select
        partition_date,
        quarantine_reason
    from {{ ref('stg_quarantined_transactions') }}
    where partition_date is not null
),

daily_totals as (
    select partition_date, count(*) as daily_quarantined_count
    from quarantined
    group by partition_date
),

reasons as (
    select
        q.partition_date,
        trim(r.reason_item) as quarantine_reason
    from quarantined as q
    cross join unnest({{ split_to_array('q.quarantine_reason', ' / ') }}) as r (reason_item)
)

select
    reasons.partition_date,
    reasons.quarantine_reason,
    count(*) as quarantined_count,
    -- Athena（Trino）では整数同士の除算が切り捨てとなるため、倍精度へ変換してから除算する
    round(cast(count(*) as double) / max(t.daily_quarantined_count), 4) as quarantined_tx_share
from reasons
inner join daily_totals as t on reasons.partition_date = t.partition_date
where reasons.quarantine_reason <> ''
group by reasons.partition_date, reasons.quarantine_reason
