{#
  会話 API の利用証跡（1 リクエスト 1 行）。
  受信イベントを起点に完了イベントを結合し、完了がない要求を is_incomplete で示す。
  完了イベントは日付をまたいでも受信日のパーティションに記録されるため、同一パーティション内で結合できる。
#}
with events as (
    select * from {{ ref('stg_chat_audit_events') }}
),

received as (
    select * from events where event_type = 'request_received'
),

completed as (
    select * from events where event_type = 'request_completed'
)

select
    r.request_id,
    r.user_sub,
    r.route,
    r.occurred_at_jst as received_at_jst,
    c.occurred_at_jst as completed_at_jst,
    c.session_id,
    c.outcome,
    c.http_status,
    c.latency_ms,
    c.message_length,
    c.input_masked,
    c.output_masked,
    c.blocked_categories,
    c.input_guardrail,
    c.output_guardrail,
    c.model_id,
    c.converse_request_ids,
    c.input_tokens,
    c.output_tokens,
    c.tool_calls,
    -- 遮断後の通知処理などで異常終了した要求は結果区分が error となるため、検知種別も併せて判定する
    coalesce(c.outcome in ('blocked_input', 'blocked_output'), false)
        or {{ array_size('c.blocked_categories') }} > 0 as is_blocked,
    c.request_id is null as is_incomplete,
    r.partition_date
from received as r
left join completed as c
    on r.request_id = c.request_id
    and r.partition_date = c.partition_date
