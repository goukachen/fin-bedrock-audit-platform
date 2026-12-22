{#
  CloudTrail イベントの staging モデル（データイベントと管理イベントを統合する）。
  - 2 つの Glue テーブルは同じ保存先を参照する場合があるため、イベント区分で絞り込み二重計上を防ぐ
  - 同一イベントが重複して配信される場合があるため、event_id 単位で 1 件に絞り込む
  - 走査量を抑えるため、Athena では直近 cloudtrail_lookback_days 日分の配信日のみを参照する
#}
with source as (
    {% for table, category in [
        ('cloudtrail_data_events', 'Data'),
        ('cloudtrail_management_events', 'Management'),
    ] %}
    select
        useridentity,
        eventtime,
        eventsource,
        eventname,
        awsregion,
        sourceipaddress,
        useragent,
        errorcode,
        requestparameters,
        resources,
        requestid,
        eventid,
        readonly,
        eventcategory
    from {{ source('audit_log', table) }}
    where eventcategory = '{{ category }}'
      and {{ recent_cloudtrail_partitions() }}
    {{ 'union all' if not loop.last }}
    {% endfor %}
),

deduplicated as (
    select
        *,
        row_number() over (partition by eventid order by eventtime) as delivery_no
    from source
)

select
    eventid as event_id,
    eventcategory as event_category,
    {{ timestamptz_to_local(iso8601_to_timestamptz('eventtime'), 'Asia/Tokyo') }}
        as occurred_at_jst,
    cast(
        {{ timestamptz_to_local(iso8601_to_timestamptz('eventtime'), 'Asia/Tokyo') }} as date
    ) as event_date_jst,
    eventsource as event_source,
    eventname as event_name,
    awsregion as aws_region,
    useridentity.type as actor_type,
    useridentity.arn as actor_arn,
    useridentity.sessioncontext.sessionissuer.username as actor_role_name,
    useridentity.invokedby as invoked_by,
    sourceipaddress as source_ip_address,
    useragent as user_agent,
    errorcode as error_code,
    requestid as aws_request_id,
    lower(readonly) = 'true' as is_read_only,
    {{ json_string_value('requestparameters', 'bucketName') }} as target_bucket,
    {{ json_string_value('requestparameters', 'key') }} as target_key,
    {{ json_string_value('requestparameters', 'modelId') }} as target_model_id,
    -- 統制設定の変更対象（操作により項目名が異なる）
    coalesce(
        {{ json_string_value('requestparameters', 'roleName') }},
        {{ json_string_value('requestparameters', 'userName') }},
        {{ json_string_value('requestparameters', 'groupName') }},
        {{ json_string_value('requestparameters', 'policyArn') }},
        {{ json_string_value('requestparameters', 'guardrailIdentifier') }},
        {{ json_string_value('requestparameters', 'trailName') }},
        {{ json_string_value('requestparameters', 'workGroup') }},
        {{ json_string_value('requestparameters', 'name') }}
    ) as target_name,
    -- 要求パラメーターで対象を特定できない場合（アクセス拒否・アクセスポイント経由など）の判定に使用する
    {{ resource_arns_text('resources') }} as resource_arns
from deduplicated
where delivery_no = 1
