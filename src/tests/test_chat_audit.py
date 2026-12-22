"""会話 API の監査イベント記録に関する完全オフライン単体テスト。

S3・DynamoDB は moto、Bedrock Runtime・Athena・SNS は unittest.mock で代替し、以下を検証する。
- 結果区分ごとに受信・完了イベントが各 1 件記録されること
- 監査イベントに会話本文・検知値・照会結果・未検証の引数が含まれないこと
- 監査イベントを記録できない場合に回答を返さないこと（フェイルクローズ）
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError
from moto import mock_aws

from chat_api.audit import AuditLogWriter, RequestAudit, build_event_key
from chat_api.handler import (
    _AUDIT_CLIENT_CONFIG,
    LAMBDA_SAFETY_MARGIN_SECONDS,
    AwsClients,
    ChatSettings,
    handle_request,
)

BUCKET = "test-audit-logs"
TABLE_NAME = "test-chat-history"
USER_ID = "user-a-sub-0001"
SESSION_ID = "session-0001"
REQUEST_ID = "JKJaXmPLvHcESHA="
MODEL_ID = "jp.anthropic.claude-haiku-4-5-20251001-v1:0"

SETTINGS = ChatSettings(
    table_name=TABLE_NAME,
    ttl_attribute_name="ttl",
    retention_days=30,
    model_id=MODEL_ID,
    guardrail_id="gr-in",
    guardrail_version="1",
    output_guardrail_id="gr-out",
    output_guardrail_version="2",
    alert_topic_arn=f"arn:aws:sns:ap-northeast-1:{'0' * 12}:test-alerts",
    audit_log_bucket=BUCKET,
    athena_workgroup="test-workgroup",
    athena_database="test_marts",
)

NONE = {"action": "NONE", "outputs": [], "assessments": [{}]}


def _blocked(category: str, match: str = "") -> dict[str, Any]:
    entity = {"type": category, "match": match, "action": "BLOCKED"}
    return {
        "action": "GUARDRAIL_INTERVENED",
        "outputs": [{"text": "遮断しました。"}],
        "assessments": [{"sensitiveInformationPolicy": {"piiEntities": [entity]}}],
    }


def _masked(text: str) -> dict[str, Any]:
    entity = {"type": "NAME", "match": "山田太郎", "action": "ANONYMIZED"}
    return {
        "action": "GUARDRAIL_INTERVENED",
        "outputs": [{"text": text}],
        "assessments": [{"sensitiveInformationPolicy": {"piiEntities": [entity]}}],
    }


def _converse(
    *tools: tuple[str, Any], text: str = "", request_id: str = "conv-1", tokens: tuple = (100, 20)
) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"text": text}] if text else []
    content += [
        {"toolUse": {"toolUseId": f"tu-{i}", "name": name, "input": args}}
        for i, (name, args) in enumerate(tools)
    ]
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": "tool_use" if tools else "end_turn",
        "usage": {"inputTokens": tokens[0], "outputTokens": tokens[1]},
        "ResponseMetadata": {"RequestId": request_id},
    }


def _bedrock(
    *replies: Any, guard_in: dict[str, Any] = NONE, guard_out: dict[str, Any] = NONE
) -> MagicMock:
    bedrock = MagicMock()
    bedrock.apply_guardrail.side_effect = lambda **kw: (
        guard_in if kw["source"] == "INPUT" else guard_out
    )
    bedrock.converse.side_effect = list(replies)
    return bedrock


def _athena(rows: list[list[str]], state: str = "SUCCEEDED") -> MagicMock:
    names = ["quarantine_reason", "quarantined_count"]
    athena = MagicMock()
    athena.start_query_execution.return_value = {"QueryExecutionId": "qid-0001"}
    athena.get_query_execution.return_value = {"QueryExecution": {"Status": {"State": state}}}
    athena.get_query_results.return_value = {
        "ResultSet": {
            "Rows": [{"Data": [{"VarCharValue": v} for v in row]} for row in [names, *rows]],
            "ResultSetMetadata": {"ColumnInfo": [{"Name": n, "Type": "varchar"} for n in names]},
        }
    }
    return athena


def _event(route: str = "POST /chat", body: Any = None, **extra: Any) -> dict[str, Any]:
    return {
        "version": "2.0",
        "routeKey": route,
        "requestContext": {
            "requestId": REQUEST_ID,
            "authorizer": {"jwt": {"claims": {"sub": USER_ID}}},
        },
        "body": json.dumps(body, ensure_ascii=False) if body is not None else None,
        **extra,
    }


def _chat(message: str = "監査観点を教えてください。") -> dict[str, Any]:
    return _event(body={"message": message, "session_id": SESSION_ID})


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, Any]]:
    """moto による会話履歴テーブルと監査ログバケットを作成する。"""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")
    with mock_aws():
        table = boto3.resource("dynamodb").create_table(
            TableName=TABLE_NAME,
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        s3 = boto3.client("s3")
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": "ap-northeast-1"},
        )
        yield table, s3


def _run(
    aws: tuple[Any, Any], event: dict[str, Any], bedrock: Any = None, athena: Any = None
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]:
    """要求を処理し、応答・受信イベント・完了イベント・イベント原文の連結を返す。"""
    table, s3 = aws
    clients = AwsClients(
        table=table,
        bedrock=bedrock or MagicMock(),
        sns=MagicMock(),
        audit_s3=s3,
        athena=athena or MagicMock(),
    )
    response = handle_request(event, SETTINGS, clients)
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    assert len(keys) == 2
    raw = {k: s3.get_object(Bucket=BUCKET, Key=k)["Body"].read().decode() for k in keys}
    received = next(json.loads(v) for k, v in raw.items() if k.endswith("_received.json"))
    completed = next(json.loads(v) for k, v in raw.items() if k.endswith("_completed.json"))
    return response, received, completed, "".join(raw.values())


# ---------------------------------------------------------------------------
# 結果区分ごとの記録
# ---------------------------------------------------------------------------


def test_answered_request_records_both_events(aws: Any) -> None:
    bedrock = _bedrock(_converse(text="回答です。"), guard_in=_masked("{NAME} の取引"))

    response, received, completed, raw = _run(aws, _chat("山田太郎 の取引"), bedrock)

    assert response["statusCode"] == 200
    assert set(received) == {
        "schema_version",
        "event_type",
        "request_id",
        "occurred_at",
        "user_sub",
        "route",
    }
    assert received["event_type"] == "request_received"
    assert received["request_id"] == completed["request_id"] == REQUEST_ID
    assert received["user_sub"] == completed["user_sub"] == USER_ID
    assert completed["event_type"] == "request_completed"
    assert completed["route"] == "POST /chat"
    assert completed["session_id"] == SESSION_ID
    assert completed["outcome"] == "answered"
    assert completed["http_status"] == 200
    assert completed["latency_ms"] >= 0
    assert completed["message_length"] == len("山田太郎 の取引")
    assert completed["input_masked"] is True
    assert completed["output_masked"] is False
    assert completed["blocked_categories"] == []
    assert completed["input_guardrail"] == "gr-in:1"
    assert completed["output_guardrail"] == "gr-out:2"
    assert completed["model_id"] == MODEL_ID
    assert completed["converse_request_ids"] == ["conv-1"]
    assert (completed["input_tokens"], completed["output_tokens"]) == (100, 20)
    assert completed["tool_calls"] == []
    # 入力・マスキング後の本文・検知値・応答のいずれも記録しない
    assert all(text not in raw for text in ("山田太郎", "{NAME}", "回答です"))


def test_blocked_input_is_recorded_without_detected_value(aws: Any) -> None:
    card = "4111-1111-1111-1111"
    bedrock = _bedrock(guard_in=_blocked("CREDIT_DEBIT_CARD_NUMBER", card))

    _, _, completed, raw = _run(aws, _chat(f"カード番号 {card}"), bedrock)

    assert completed["outcome"] == "blocked_input"
    assert completed["http_status"] == 200
    assert completed["blocked_categories"] == ["CREDIT_DEBIT_CARD_NUMBER"]
    assert completed["input_masked"] is False
    assert completed["output_masked"] is None
    assert completed["output_guardrail"] is None
    assert completed["model_id"] is None
    assert card not in raw


def test_phone_number_is_not_recorded(aws: Any) -> None:
    phone = "090-1234-5678"
    bedrock = _bedrock(
        _converse(text=f"連絡先は {phone} です。"),
        guard_in=_masked("{PHONE} の取引"),
        guard_out=_masked("連絡先は {PHONE} です。"),
    )

    _, _, completed, raw = _run(aws, _chat(f"{phone} の取引"), bedrock)

    assert completed["input_masked"] is True and completed["output_masked"] is True
    assert phone not in raw


def test_blocked_output_is_recorded_with_model_usage(aws: Any) -> None:
    bedrock = _bedrock(_converse(text="機密の応答"), guard_out=_blocked("PASSWORD", "秘密"))

    _, _, completed, raw = _run(aws, _chat(), bedrock)

    assert completed["outcome"] == "blocked_output"
    assert completed["blocked_categories"] == ["PASSWORD"]
    assert completed["model_id"] == MODEL_ID
    assert completed["input_tokens"] == 100
    assert "機密の応答" not in raw and "秘密" not in raw


def test_history_request_is_recorded(aws: Any) -> None:
    event = _event("GET /sessions/{session_id}/messages", pathParameters={"session_id": SESSION_ID})

    response, _, completed, _ = _run(aws, event)

    assert response["statusCode"] == 200
    assert completed["outcome"] == "history_returned"
    assert completed["session_id"] == SESSION_ID
    assert completed["message_length"] is None


@pytest.mark.parametrize(
    ("event", "status", "route"),
    [
        (_event(body={"message": "質問", "session_id": "不正な値"}), 400, "POST /chat"),
        (_event(body={"message": " "}), 400, "POST /chat"),
        (_event("DELETE /不正な値"), 404, "unknown"),
    ],
)
def test_invalid_request_records_no_unvalidated_value(
    aws: Any, event: dict[str, Any], status: int, route: str
) -> None:
    response, received, completed, raw = _run(aws, event)

    assert response["statusCode"] == completed["http_status"] == status
    assert completed["outcome"] == "invalid_request"
    assert completed["session_id"] is None
    assert received["route"] == completed["route"] == route
    assert "不正な値" not in raw


def test_unavailable_bedrock_is_recorded(aws: Any) -> None:
    bedrock = MagicMock()
    bedrock.apply_guardrail.side_effect = ConnectTimeoutError(endpoint_url="https://example")

    response, _, completed, _ = _run(aws, _chat(), bedrock)

    assert response["statusCode"] == completed["http_status"] == 503
    assert completed["outcome"] == "unavailable"
    assert completed["input_guardrail"] is None
    assert completed["session_id"] == SESSION_ID


def test_history_save_failure_is_recorded_as_error(aws: Any) -> None:
    table, s3 = aws
    failing_table = MagicMock()
    failing_table.query.return_value = {"Items": []}
    failing_table.put_item.side_effect = RuntimeError("内部情報")

    response, _, completed, raw = _run((failing_table, s3), _chat(), _bedrock(_converse(text="可")))

    assert response["statusCode"] == completed["http_status"] == 500
    assert completed["outcome"] == "error"
    assert "内部情報" not in raw


# ---------------------------------------------------------------------------
# 照会ツールの記録
# ---------------------------------------------------------------------------


def test_successful_tool_call_records_arguments_and_query_id(aws: Any) -> None:
    bedrock = _bedrock(
        _converse(("get_quarantine_reason_summary", {"date": "2026-12-08"})),
        _converse(text="4 件です。", request_id="conv-2", tokens=(300, 40)),
    )

    _, _, completed, raw = _run(aws, _chat(), bedrock, _athena([["金額不正", "4"]]))

    assert completed["tool_calls"] == [
        {
            "name": "get_quarantine_reason_summary",
            "arguments": {"date": "2026-12-08"},
            "status": "succeeded",
            "row_count": 1,
            "query_execution_ids": ["qid-0001"],
        }
    ]
    assert completed["converse_request_ids"] == ["conv-1", "conv-2"]
    assert (completed["input_tokens"], completed["output_tokens"]) == (400, 60)
    assert "金額不正" not in raw


def test_defaulted_arguments_and_second_query_are_recorded(aws: Any) -> None:
    """省略された引数は適用値を、0 件時の追加照会は実行 ID を記録する。"""
    bedrock = _bedrock(
        _converse(("get_account_risk_ranking", {"date": "2026-12-08"})), _converse(text="なし")
    )

    _, _, completed, _ = _run(aws, _chat(), bedrock, _athena([]))

    (call,) = completed["tool_calls"]
    assert call["arguments"] == {"date": "2026-12-08", "min_level": "medium", "limit": 10}
    assert call["row_count"] == 0
    assert len(call["query_execution_ids"]) == 2


def test_rejected_tool_calls_record_no_model_generated_text(aws: Any) -> None:
    """検証で拒否した引数・未定義のツール名は記録しない（1 回あたりの上限超過分も記録対象）。"""
    bedrock = _bedrock(
        _converse(
            ("get_quarantine_reason_summary", {"date": "山田太郎"}),
            ("get_quarantine_reason_summary", {"date": "2026-12-08", "山田太郎": 1}),
            ("ツール山田太郎", {}),
            ("get_risk_forecast", {"date": "2026-12-08"}),
        ),
        _converse(text="確認できませんでした。"),
    )

    _, _, completed, raw = _run(aws, _chat(), bedrock)

    calls = completed["tool_calls"]
    assert [c["name"] for c in calls] == [
        "get_quarantine_reason_summary",
        "get_quarantine_reason_summary",
        "unknown",
        "get_risk_forecast",
    ]
    assert all(c["status"] == "rejected" and c["arguments"] is None for c in calls)
    assert all(c["row_count"] is None and c["query_execution_ids"] == [] for c in calls)
    assert "山田太郎" not in raw


def test_failed_query_is_recorded_as_failed(aws: Any) -> None:
    bedrock = _bedrock(
        _converse(("get_risk_forecast", {"date": "2026-12-08"})), _converse(text="失敗")
    )

    _, _, completed, _ = _run(aws, _chat(), bedrock, _athena([], state="FAILED"))

    (call,) = completed["tool_calls"]
    assert call["status"] == "failed"
    assert call["query_execution_ids"] == ["qid-0001"]


def test_timed_out_query_is_recorded_as_timed_out() -> None:
    from chat_api.audit import ModelUsage
    from chat_api.tools import AthenaToolExecutor, AthenaToolSettings

    usage = ModelUsage()
    executor = AthenaToolExecutor(
        MagicMock(), AthenaToolSettings("wg", "db"), tool_calls=usage.tool_calls
    )
    executor.execute("tu", "get_risk_forecast", {"date": "2026-12-08"}, timeout_seconds=0)

    assert [c.status for c in usage.tool_calls] == ["timed_out"]


def test_query_timeout_during_polling_keeps_execution_id() -> None:
    """照会の開始後に期限を超過した場合は、実行 ID を残して時間超過と記録する。"""
    from chat_api.audit import ModelUsage
    from chat_api.tools import AthenaToolExecutor, AthenaToolSettings

    now = [0.0]
    usage = ModelUsage()
    executor = AthenaToolExecutor(
        _athena([], state="RUNNING"),
        AthenaToolSettings("wg", "db"),
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        clock=lambda: now[0],
        tool_calls=usage.tool_calls,
    )
    executor.execute("tu", "get_risk_forecast", {"date": "2026-12-08"}, timeout_seconds=8)

    (call,) = usage.tool_calls
    assert call.status == "timed_out"
    assert call.query_execution_ids == ["qid-0001"]
    assert call.row_count is None


def test_tool_calls_survive_later_model_failure(aws: Any) -> None:
    """データ照会後にモデル呼び出しが失敗しても、照会の事実とリクエスト ID を記録する。"""
    throttled = ClientError(
        {
            "Error": {"Code": "ThrottlingException", "Message": "x"},
            "ResponseMetadata": {"RequestId": "conv-2"},
        },
        "Converse",
    )
    bedrock = _bedrock(
        _converse(("get_quarantine_reason_summary", {"date": "2026-12-08"})), throttled
    )

    response, _, completed, _ = _run(aws, _chat(), bedrock, _athena([["金額不正", "4"]]))

    assert response["statusCode"] == 503
    assert completed["outcome"] == "unavailable"
    assert completed["tool_calls"][0]["status"] == "succeeded"
    assert completed["converse_request_ids"] == ["conv-1", "conv-2"]


# ---------------------------------------------------------------------------
# フェイルクローズ
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        ReadTimeoutError(endpoint_url="https://example"),
        ClientError({"Error": {"Code": "PreconditionFailed", "Message": "x"}}, "PutObject"),
    ],
)
def test_received_write_failure_stops_processing(
    aws: Any, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    bedrock, athena, audit_s3, table = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    audit_s3.put_object.side_effect = error
    clients = AwsClients(
        table=table, bedrock=bedrock, sns=MagicMock(), audit_s3=audit_s3, athena=athena
    )

    response = handle_request(_chat(), SETTINGS, clients)

    assert response["statusCode"] == 500
    audit_s3.put_object.assert_called_once()
    assert bedrock.mock_calls == athena.mock_calls == table.mock_calls == []
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_completed_write_failure_withholds_reply(aws: Any) -> None:
    audit_s3 = MagicMock()
    audit_s3.put_object.side_effect = [{}, ReadTimeoutError(endpoint_url="https://example")]
    clients = AwsClients(
        table=aws[0],
        bedrock=_bedrock(_converse(text="返してはならない回答")),
        sns=MagicMock(),
        audit_s3=audit_s3,
        athena=MagicMock(),
    )

    response = handle_request(_chat(), SETTINGS, clients)

    assert response["statusCode"] == 500
    assert "返してはならない回答" not in response["body"]


def test_missing_bucket_setting_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUDIT_LOG_BUCKET", raising=False)
    with pytest.raises(RuntimeError, match="AUDIT_LOG_BUCKET"):
        ChatSettings.from_env()


# ---------------------------------------------------------------------------
# 部品単体
# ---------------------------------------------------------------------------


def test_event_key_uses_jst_received_date_and_encodes_request_id() -> None:
    received_at = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)

    assert (
        build_event_key("a/b=", received_at, "completed")
        == "chat_events/dt=2026-12-22/a%2Fb%3D_completed.json"
    )


def test_existing_event_is_never_overwritten(aws: Any) -> None:
    writer = AuditLogWriter(aws[1], BUCKET)
    audit = RequestAudit(request_id="r-1", user_sub=USER_ID, route="POST /chat")
    writer.write_received(audit)

    with pytest.raises(ClientError, match="PreconditionFailed"):
        writer.write_received(replace(audit, user_sub="other"))


def test_missing_request_id_is_marked_as_direct_invocation(aws: Any) -> None:
    event = _event("GET /unknown")
    del event["requestContext"]["requestId"]

    _, received, completed, _ = _run(aws, event)

    assert received["request_id"].startswith("direct-")
    assert received["request_id"] == completed["request_id"]


def test_audit_write_fits_in_lambda_safety_margin() -> None:
    """完了イベントの記録が Lambda タイムアウト前の安全余裕に収まることを確認する。"""
    config = _AUDIT_CLIENT_CONFIG
    assert config.connect_timeout + config.read_timeout < LAMBDA_SAFETY_MARGIN_SECONDS
    assert config.retries["total_max_attempts"] == 1
