{#
  整合性テスト：mart_account_risk_scores のスコアが仕様どおりであることを検査する。
  - risk_score が NULL、または 0〜100 の範囲外
  - risk_score が構成要素の点数の合計（上限 100 を適用）と一致しない
  - risk_level が閾値（risk_level_high_min / risk_level_medium_min）と一致しない
  - 履歴が risk_history_min_days 未満なのに金額乖離の点数が付与されている
  - 口座 × 取込日の粒度で重複している
  に該当する行を返す。
#}
with scores as (
    select * from {{ ref('mart_account_risk_scores') }}
),

duplicated as (
    select partition_date, account_id
    from scores
    group by partition_date, account_id
    having count(*) > 1
)

select
    s.partition_date,
    s.account_id,
    s.risk_score,
    s.risk_level
from scores as s
where
    s.risk_score is null
    or s.risk_score < 0
    or s.risk_score > 100
    or abs(
        s.risk_score
        - least(
            s.high_value_points
            + s.late_night_points
            + s.frequent_account_points
            + s.pii_suspected_points
            + s.amount_deviation_points,
            100
        )
    ) > 1e-9
    or s.risk_level <> case
        when s.risk_score >= {{ var('risk_level_high_min') }} then 'high'
        when s.risk_score >= {{ var('risk_level_medium_min') }} then 'medium'
        else 'low'
    end
    or (s.history_days < {{ var('risk_history_min_days') }} and s.amount_deviation_points <> 0)
    or exists (
        select 1 from duplicated as d
        where d.partition_date = s.partition_date and d.account_id = s.account_id
    )
