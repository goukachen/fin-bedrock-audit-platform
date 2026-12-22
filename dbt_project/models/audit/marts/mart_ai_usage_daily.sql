{#
  会話 API の日次利用状況（受信日 × 利用者）。
  遮断率は、Guardrail の評価対象となる POST /chat の要求数に対する割合とする。
#}
{% set tools = [
    'get_daily_compliance_summary',
    'list_flagged_transactions',
    'get_quarantine_reason_summary',
    'get_account_risk_ranking',
    'get_risk_forecast',
] %}
with requests as (
    select * from {{ ref('mart_ai_audit_requests') }}
),

request_totals as (
    select
        partition_date,
        user_sub,
        count(*) as request_count,
        count(*) filter (where route = 'POST /chat') as chat_request_count,
        count(*) filter (where is_blocked) as blocked_count,
        count(*) filter (where is_incomplete) as incomplete_count,
        count(*) filter (where outcome in ('unavailable', 'error')) as failed_count,
        coalesce(sum(input_tokens), 0) as input_tokens,
        coalesce(sum(output_tokens), 0) as output_tokens
    from requests
    group by partition_date, user_sub
),

tool_totals as (
    select
        r.partition_date,
        r.user_sub,
        count(*) as tool_call_count,
        {% for tool in tools %}
        count(*) filter (where t.name = '{{ tool }}' and t.status = 'succeeded')
            as {{ tool }}_count,
        {% endfor %}
        count(*) filter (where t.status <> 'succeeded') as unsuccessful_tool_call_count
    from requests as r
    -- 構造体の配列は DuckDB・Athena とも構造体 1 列として展開される
    cross join unnest(r.tool_calls) as x (t)
    group by r.partition_date, r.user_sub
)

select
    r.partition_date,
    r.user_sub,
    r.request_count,
    r.chat_request_count,
    r.blocked_count,
    round(cast(r.blocked_count as double) / nullif(r.chat_request_count, 0), 4) as blocked_rate,
    r.incomplete_count,
    r.failed_count,
    r.input_tokens,
    r.output_tokens,
    coalesce(t.tool_call_count, 0) as tool_call_count,
    {% for tool in tools %}
    coalesce(t.{{ tool }}_count, 0) as {{ tool }}_count,
    {% endfor %}
    coalesce(t.unsuccessful_tool_call_count, 0) as unsuccessful_tool_call_count
from request_totals as r
left join tool_totals as t
    on r.partition_date = t.partition_date
    and r.user_sub = t.user_sub
