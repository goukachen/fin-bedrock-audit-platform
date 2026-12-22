{# 日次利用状況の一意性（受信日 × 利用者）と、要求数の合計が利用証跡の件数と一致することを検査する #}
with usage_totals as (
    select
        partition_date,
        user_sub,
        count(*) as row_count,
        sum(request_count) as request_count
    from {{ ref('mart_ai_usage_daily') }}
    group by partition_date, user_sub
),

request_totals as (
    select partition_date, user_sub, count(*) as request_count
    from {{ ref('mart_ai_audit_requests') }}
    group by partition_date, user_sub
)

select
    coalesce(u.partition_date, r.partition_date) as partition_date,
    coalesce(u.user_sub, r.user_sub) as user_sub,
    u.row_count,
    u.request_count as usage_request_count,
    r.request_count as audit_request_count
from usage_totals as u
full outer join request_totals as r
    on u.partition_date = r.partition_date
    and u.user_sub = r.user_sub
where coalesce(u.row_count, 0) <> 1
   or coalesce(u.request_count, 0) <> coalesce(r.request_count, 0)
