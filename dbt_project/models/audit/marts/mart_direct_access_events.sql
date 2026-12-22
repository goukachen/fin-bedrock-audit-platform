{#
  会話 API を経由しない操作の一覧（確認対象の抽出が目的であり、不正の確定ではない）。
  dbt・Terraform による正当な管理操作も含まれる。
  本システムのロールは、正規の処理に該当する操作のみを除外する。ロール単位で一律に除外すると、
  ロールの権限が悪用された場合（例：会話 API のロールによる監査イベントの参照）を検知できないためである。
  対象は要求パラメーターのバケット名と対象リソースの ARN の双方で判定する。いずれでも特定できない
  データイベントは、証跡が監視対象のリソースのみを記録することから、除外せず未分類として残す。
#}
{% set prefix = var('audit_resource_prefix') %}
{% set chat_role = prefix ~ '-chat-api-role' %}
{% set validator_role = prefix ~ '-validator-role' %}
with events as (
    select * from {{ ref('stg_cloudtrail_events') }}
),

classified as (
    select
        *,
        case
            when event_source = 'bedrock.amazonaws.com'
                and event_name in (
                    'Converse', 'ConverseStream', 'InvokeModel',
                    'InvokeModelWithResponseStream', 'InvokeModelWithBidirectionalStream',
                    'StartAsyncInvoke', 'CreateModelInvocationJob'
                )
                then 'model_invocation'
            when event_category = 'Data' and event_source = 's3.amazonaws.com'
                and (target_bucket like '{{ prefix }}-raw-%'
                    or target_bucket like '{{ prefix }}-quarantine-%'
                    or resource_arns like '%arn:aws:s3:::{{ prefix }}-raw-%'
                    or resource_arns like '%arn:aws:s3:::{{ prefix }}-quarantine-%')
                then 'sensitive_object_access'
            when event_category = 'Data' and event_source = 's3.amazonaws.com'
                and (target_bucket like '{{ prefix }}-audit-logs-%'
                    or resource_arns like '%arn:aws:s3:::{{ prefix }}-audit-logs-%')
                then 'audit_log_access'
            -- 証跡のデータイベントは会話履歴テーブルのみを対象とするため、テーブル名の判定は不要
            when event_category = 'Data' and event_source = 'dynamodb.amazonaws.com'
                then 'chat_history_access'
            when event_category = 'Data' then 'unclassified_data_access'
            when event_category = 'Management' and (
                (event_source = 'cloudtrail.amazonaws.com' and event_name in (
                    'StopLogging', 'DeleteTrail', 'UpdateTrail', 'PutEventSelectors'
                ))
                or (event_source = 'bedrock.amazonaws.com' and event_name in (
                    'UpdateGuardrail', 'DeleteGuardrail'
                ))
                or (event_source = 's3.amazonaws.com' and event_name in (
                    'PutBucketPolicy', 'DeleteBucketPolicy', 'PutBucketLifecycle',
                    'PutBucketPublicAccessBlock', 'DeleteBucketPublicAccessBlock', 'DeleteBucket',
                    'PutBucketVersioning'
                ))
                or (event_source = 'iam.amazonaws.com' and event_name in (
                    'PutRolePolicy', 'DeleteRolePolicy', 'AttachRolePolicy', 'DetachRolePolicy',
                    'UpdateAssumeRolePolicy', 'CreateAccessKey', 'PutUserPolicy',
                    'AttachUserPolicy', 'PutGroupPolicy', 'AttachGroupPolicy',
                    'CreatePolicyVersion'
                ))
                or (event_source = 'athena.amazonaws.com' and event_name = 'UpdateWorkGroup')
            ) then 'control_change'
        end as access_category,
        -- 正規の処理の判定で NULL との比較により行が欠落しないよう、空文字へ置き換える
        coalesce(actor_role_name, '') as role_name,
        coalesce(target_bucket, '') as bucket_name,
        coalesce(target_key, '') as object_key
    from events
)

select
    event_id,
    occurred_at_jst,
    event_date_jst,
    access_category,
    event_source,
    event_name,
    aws_region,
    actor_type,
    actor_arn,
    actor_role_name,
    invoked_by,
    -- Athena が照会の過程で行う S3 への操作は件数が多いため、一覧で絞り込めるよう区別する。
    -- Athena 経由の監査ログの閲覧も確認対象であるため、行は除外しない
    coalesce(invoked_by, '') = 'athena.amazonaws.com' as is_via_athena,
    source_ip_address,
    user_agent,
    coalesce(
        target_model_id,
        target_bucket || coalesce('/' || target_key, ''),
        target_name,
        nullif(resource_arns, '')
    ) as target,
    is_read_only,
    error_code,
    error_code is not null as is_failed,
    aws_request_id
from classified
where access_category is not null
  and not (
      role_name = '{{ chat_role }}' and (
          (access_category = 'model_invocation' and event_name = 'Converse')
          or (access_category = 'chat_history_access' and event_name in ('Query', 'PutItem'))
          -- 失敗した書き込みは、記録済みの監査イベントを上書きしようとした可能性があるため除外しない
          or (
              access_category = 'audit_log_access'
              and error_code is null
              and event_name = 'PutObject'
              and object_key like 'chat_events/%'
          )
      )
  )
  and not (
      role_name = '{{ validator_role }}'
      and access_category = 'sensitive_object_access'
      and (
          (event_name = 'GetObject' and bucket_name like '{{ prefix }}-raw-%')
          or (event_name = 'PutObject' and bucket_name like '{{ prefix }}-quarantine-%')
      )
  )
