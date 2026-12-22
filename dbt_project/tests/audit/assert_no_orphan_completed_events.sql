{# 受信イベントのない完了イベントを検出する（受信イベントの欠落・削除の疑い） #}
select
    c.request_id,
    c.partition_date
from {{ ref('stg_chat_audit_events') }} as c
left join {{ ref('stg_chat_audit_events') }} as r
    on c.request_id = r.request_id
    and c.partition_date = r.partition_date
    and r.event_type = 'request_received'
where c.event_type = 'request_completed'
  and r.request_id is null
