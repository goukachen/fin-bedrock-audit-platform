{#
  会話 API の監査イベントの staging モデル（受信・完了を 1 行ずつ保持する）。
  受信イベントに存在しない項目（結果区分・ツール実行など）は NULL となる。
#}
with source as (
    select * from {{ source('audit_log', 'chat_audit_events') }}
)

select
    schema_version,
    event_type,
    request_id,
    {{ timestamptz_to_local(iso8601_to_timestamptz('occurred_at'), 'Asia/Tokyo') }}
        as occurred_at_jst,
    user_sub,
    route,
    session_id,
    outcome,
    http_status,
    latency_ms,
    message_length,
    input_masked,
    output_masked,
    blocked_categories,
    input_guardrail,
    output_guardrail,
    model_id,
    converse_request_ids,
    input_tokens,
    output_tokens,
    tool_calls,
    try_cast(dt as date) as partition_date
from source
