{#
  監査イベントの突合テスト：受信日ごとに「受信件数 = 完了件数 + 未完了件数」が成立し、
  受信のない完了イベントが存在しないことを検査する。証跡の欠落・重複を検知する。
  未完了の要求自体は想定される事象であり、失敗とはしない（mart_ai_audit_requests で確認する）。
#}
with events as (
    select * from {{ ref('stg_chat_audit_events') }}
),

event_counts as (
    select
        partition_date,
        count(*) filter (where event_type = 'request_received') as received_count,
        count(*) filter (where event_type = 'request_completed') as completed_count
    from events
    group by partition_date
),

incomplete_counts as (
    select
        partition_date,
        count(*) filter (where is_incomplete) as incomplete_count
    from {{ ref('mart_ai_audit_requests') }}
    group by partition_date
)

select
    e.partition_date,
    e.received_count,
    e.completed_count,
    i.incomplete_count
from event_counts as e
left join incomplete_counts as i on e.partition_date = i.partition_date
where e.received_count <> e.completed_count + coalesce(i.incomplete_count, 0)
