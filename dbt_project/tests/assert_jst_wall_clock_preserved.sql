{#
  JST 正規化の回帰テスト。
  入力のオフセットが +09:00 の取引について、transacted_at_jst の「時」が入力文字列の「時」と一致することを検証する。
  アダプター間でタイムゾーン変換の挙動が異なる（Athena は cast 時に UTC 換算する）ため、
  深夜帯判定の誤りを未然に検知する目的で配置する。1 行でも返れば失敗となる。
#}
select
    s.tx_id,
    src.tx_date,
    s.transacted_at_jst
from {{ ref('stg_transactions') }} as s
inner join {{ source('local_lake', 'transactions') }} as src
    on s.tx_id = src.tx_id
where src.tx_date like '%+09:00'
    and extract(hour from s.transacted_at_jst) <> cast(substr(src.tx_date, 12, 2) as integer)
