{#
  JST 正規化の回帰テスト。
  入力のオフセットが +09:00 の取引について、transacted_at_jst の「時」が入力文字列の「時」と一致することを検証する。
  アダプター間でタイムゾーン変換の挙動が異なる（Athena は cast 時に UTC 換算する）ため、
  深夜帯判定の誤りを未然に検知する目的で配置する。1 行でも返れば失敗となる。

  前提：tx_date は ISO 8601 の固定形式（YYYY-MM-DDTHH:MM:SS+HH:MM）であり、12〜13 文字目が「時」を表す。
  検証対象（+09:00 の行）が 0 件の場合は検知力がないため、その旨を示す 1 行を返して失敗させる。
#}
with targets as (
    select
        s.tx_id,
        src.tx_date,
        s.transacted_at_jst
    from {{ ref('stg_transactions') }} as s
    inner join {{ source('local_lake', 'transactions') }} as src
        on s.tx_id = src.tx_id
    where src.tx_date like '%+09:00'
),

mismatches as (
    select
        tx_id,
        tx_date,
        'JST の時刻が入力と一致しない' as failure_reason
    from targets
    where extract(hour from transacted_at_jst) <> cast(substr(tx_date, 12, 2) as integer)
),

no_targets as (
    select
        cast(null as varchar) as tx_id,
        cast(null as varchar) as tx_date,
        '検証対象（+09:00 の取引）が 0 件' as failure_reason
    from (select count(*) as target_count from targets) as counts
    where counts.target_count = 0
)

select * from mismatches
union all
select * from no_targets
