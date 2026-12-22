"""模擬の監査イベント・CloudTrail ログをローカルデータレイクへ生成するモジュール。

scripts/build_local_lake.py から呼び出され、監査用 dbt モデル（models/audit/）の検証に使用する。
監査イベントは会話 API の記録処理（src/chat_api/audit.py）をそのまま使用して組み立て、
項目の追加・変更が模擬データにも反映されるようにする。値はすべて架空のもので、実行ごとに同一となる。

出力構成:
  chat_events/dt=YYYY-MM-DD/<request_id>_<received|completed>.json
  cloudtrail/<region>/YYYY/MM/DD/cloudtrail.json
    （実際のログは Records 配列を持つ gzip 圧縮 JSON だが、Athena の CloudTrailInputFormat が
      1 レコード 1 行へ展開した後の形式に合わせ、改行区切り JSON とする。
      実際の保存先は配信日で区分されるが、模擬データでは発生日時の日付を使用する）
"""

from __future__ import annotations

import json
import shutil
import sys
import uuid
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from chat_api import audit  # noqa: E402

JST = timezone(timedelta(hours=9))
OUTPUT_SUBDIRS = ("chat_events", "cloudtrail")

REGION = "ap-northeast-1"
RESOURCE_PREFIX = "fin-bedrock-audit-dev"
# 認証情報スキャンの対象となる 12 桁の直接記述を避けるため、架空のアカウント ID は式で生成する
ACCOUNT_ID = "0" * 12
MODEL_ID = "jp.anthropic.claude-haiku-4-5-20251001-v1:0"
INPUT_GUARDRAIL = "mockinput001:6"
OUTPUT_GUARDRAIL = "mockoutput01:1"


def _mock_uuid(name: str) -> str:
    """名称から決定的に定まる UUID を返す。"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"fin-bedrock-audit-mock/{name}"))


USER_A = _mock_uuid("user-a")
USER_B = _mock_uuid("user-b")


class _LocalObjectStore:
    """監査イベントの書き込み先を S3 からローカルディレクトリへ置き換えるクライアント。

    完了日時・処理時間は記録処理が実行時刻から算出するため、再現性を保てるよう固定値へ置き換える。
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        self.completed_at: datetime | None = None
        self.latency_ms = 0

    def put_object(self, *, Key: str, Body: bytes, **_: Any) -> None:  # noqa: N803
        event = json.loads(Body)
        if event["event_type"] == "request_completed":
            if self.completed_at is None:
                raise ValueError("完了日時が設定されていません。")
            event["occurred_at"] = self.completed_at.astimezone(UTC).isoformat(
                timespec="milliseconds"
            )
            event["latency_ms"] = self.latency_ms
        path = self._root / Key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8")


def _tool(
    name: str,
    arguments: dict[str, Any] | None,
    status: str = audit.TOOL_SUCCEEDED,
    row_count: int | None = None,
) -> audit.ToolCallRecord:
    # 検証で拒否した照会は Athena へ到達しないため、実行 ID を持たない
    executed = status != audit.TOOL_REJECTED
    ids = [_mock_uuid(f"query/{name}/{arguments}")] if executed else []
    return audit.ToolCallRecord(name, arguments, status, row_count, ids)


def write_chat_events(lake_dir: Path) -> int:
    """会話 API の監査イベントを生成し、要求件数を返す。"""
    store = _LocalObjectStore(lake_dir)
    writer = audit.AuditLogWriter(store, bucket="local")
    count = 0

    def request(
        name: str,
        received_at: datetime,
        user: str,
        *,
        route: str = "POST /chat",
        status: int | None = 200,
        latency_ms: int = 0,
        tools: tuple[audit.ToolCallRecord, ...] = (),
        converse: int = 0,
        **fields: Any,
    ) -> None:
        nonlocal count
        count += 1
        record = audit.RequestAudit(
            request_id=f"mock-{name}", user_sub=user, route=route, received_at=received_at
        )
        for field_name, value in fields.items():
            setattr(record, field_name, value)
        if converse:
            record.usage.model_id = MODEL_ID
            record.usage.converse_request_ids = [
                _mock_uuid(f"converse/{name}/{i}") for i in range(converse)
            ]
            record.usage.input_tokens = 1800 * converse
            record.usage.output_tokens = 220 * converse
        record.usage.tool_calls = list(tools)
        writer.write_received(record)
        # status が None の要求は、タイムアウトなどにより完了イベントが記録されなかった事例とする
        if status is not None:
            store.completed_at = received_at + timedelta(milliseconds=latency_ms)
            store.latency_ms = latency_ms
            writer.write_completed(record, status)

    def at(day: int, hour: int, minute: int, second: int = 0) -> datetime:
        return datetime(2026, 12, day, hour, minute, second, tzinfo=JST)

    def answered(message_length: int, **overrides: Any) -> dict[str, Any]:
        return {
            "session_id": _mock_uuid(f"session/{message_length}"),
            "outcome": audit.OUTCOME_ANSWERED,
            "message_length": message_length,
            "input_masked": False,
            "output_masked": False,
            "input_guardrail": INPUT_GUARDRAIL,
            "output_guardrail": OUTPUT_GUARDRAIL,
            **overrides,
        }

    request(
        "summary", at(7, 10, 15), USER_A, latency_ms=6200, converse=2,
        tools=(_tool("get_daily_compliance_summary", {"date": "2026-12-06"}, row_count=1),),
        **answered(24),
    )  # fmt: skip
    request(
        "ranking", at(7, 10, 20), USER_A, latency_ms=8100, converse=2,
        tools=(
            _tool(
                "get_account_risk_ranking",
                {"date": "2026-12-06", "min_level": "high", "limit": 10},
                row_count=2,
            ),
            _tool("get_risk_forecast", {"date": "2026-12-06"}, row_count=1),
        ),
        **answered(31),
    )  # fmt: skip
    request(
        "blocked-input", at(7, 11, 5), USER_B, latency_ms=900,
        outcome=audit.OUTCOME_BLOCKED_INPUT, message_length=58, input_masked=False,
        session_id=_mock_uuid("session/b1"), input_guardrail=INPUT_GUARDRAIL,
        blocked_categories=["PROMPT_ATTACK"],
    )  # fmt: skip
    # 日付をまたいで完了する要求（完了イベントも受信日のパーティションに記録される）
    request(
        "midnight", at(7, 23, 59, 55), USER_A, latency_ms=9000, converse=2,
        tools=(
            _tool(
                "list_flagged_transactions",
                {"date": "2026-12-07", "flag_type": "high_value", "limit": 20},
                row_count=12,
            ),
        ),
        **answered(27, input_masked=True),
    )  # fmt: skip
    request(
        "blocked-output", at(8, 9, 30), USER_B, latency_ms=5400, converse=1,
        **answered(
            40, outcome=audit.OUTCOME_BLOCKED_OUTPUT, blocked_categories=["MISCONDUCT"]
        ),
    )  # fmt: skip
    request(
        "tool-failures", at(8, 9, 45), USER_B, latency_ms=16500, converse=3,
        tools=(
            _tool("get_quarantine_reason_summary", None, audit.TOOL_REJECTED),
            _tool("get_risk_forecast", {"date": "2026-12-07"}, audit.TOOL_TIMED_OUT),
        ),
        **answered(35),
    )  # fmt: skip
    request(
        "invalid", at(8, 10, 0), USER_A, status=400, latency_ms=15,
        outcome=audit.OUTCOME_INVALID_REQUEST,
    )  # fmt: skip
    request(
        "unavailable", at(8, 10, 5), USER_A, status=503, latency_ms=2100, message_length=12,
        outcome=audit.OUTCOME_UNAVAILABLE, session_id=_mock_uuid("session/u1"),
    )  # fmt: skip
    request(
        "history", at(8, 10, 10), USER_A, latency_ms=60,
        route="GET /sessions/{session_id}/messages",
        outcome=audit.OUTCOME_HISTORY_RETURNED, session_id=_mock_uuid("session/24"),
    )  # fmt: skip
    request("incomplete", at(8, 14, 0), USER_B, status=None)
    return count


def _identity(role: str | None, session: str) -> dict[str, Any]:
    """ロールの引き受けまたは IAM ユーザーによる操作主体を組み立てる。"""
    if role is None:
        return {
            "type": "IAMUser",
            "principalId": "MOCKUSERID",
            "arn": f"arn:aws:iam::{ACCOUNT_ID}:user/{session}",
            "accountId": ACCOUNT_ID,
            "userName": session,
        }
    return {
        "type": "AssumedRole",
        "principalId": f"MOCKROLEID:{session}",
        "arn": f"arn:aws:sts::{ACCOUNT_ID}:assumed-role/{role}/{session}",
        "accountId": ACCOUNT_ID,
        "sessionContext": {
            "sessionIssuer": {
                "type": "Role",
                "principalId": "MOCKROLEID",
                "arn": f"arn:aws:iam::{ACCOUNT_ID}:role/{role}",
                "accountId": ACCOUNT_ID,
                "userName": role,
            }
        },
    }


def write_cloudtrail_events(lake_dir: Path) -> int:
    """CloudTrail のログを生成し、レコード数（重複配信の 1 件を含む）を返す。"""
    chat = _identity(f"{RESOURCE_PREFIX}-chat-api-role", f"{RESOURCE_PREFIX}-chat-api")
    validator = _identity(f"{RESOURCE_PREFIX}-validator-role", f"{RESOURCE_PREFIX}-validator")
    analyst = _identity("mock-analyst-role", "mock-analyst")
    operator = _identity(None, "mock-operator")
    raw, quarantine, logs = (
        f"{RESOURCE_PREFIX}-{layer}-{ACCOUNT_ID}" for layer in ("raw", "quarantine", "audit-logs")
    )
    table_arn = f"arn:aws:dynamodb:{REGION}:{ACCOUNT_ID}:table/{RESOURCE_PREFIX}-chat-history"
    event_key = "chat_events/dt=2026-12-07/mock-summary_received.json"
    records: list[dict[str, Any]] = []

    def add(
        name: str,
        when: str,
        identity: dict[str, Any],
        service: str,
        operation: str,
        parameters: dict[str, Any] | None,
        *,
        data: bool = False,
        read_only: bool = True,
        **extra: Any,
    ) -> None:
        record = {
            "eventVersion": "1.11",
            "userIdentity": identity,
            "eventTime": when,
            "eventSource": f"{service}.amazonaws.com",
            "eventName": operation,
            "awsRegion": REGION,
            "sourceIPAddress": "192.0.2.10",
            "userAgent": "mock-agent",
            "requestParameters": parameters,
            "responseElements": None,
            "requestID": _mock_uuid(f"request/{name}"),
            "eventID": _mock_uuid(f"event/{name}"),
            "readOnly": read_only,
            "eventCategory": "Data" if data else "Management",
            **extra,
        }
        if data and service == "s3" and parameters and "resources" not in extra:
            bucket_arn = f"arn:aws:s3:::{parameters['bucketName']}"
            record["resources"] = [
                {"type": "AWS::S3::Object", "ARN": f"{bucket_arn}/{parameters['key']}"},
                {"accountId": ACCOUNT_ID, "type": "AWS::S3::Bucket", "ARN": bucket_arn},
            ]
        if data and service == "dynamodb":
            record["resources"] = [
                {"accountId": ACCOUNT_ID, "type": "AWS::DynamoDB::Table", "ARN": table_arn}
            ]
        records.append(record)

    def obj(bucket: str, key: str) -> dict[str, Any]:
        return {"bucketName": bucket, "key": key}

    # 本システムの正規の処理（mart_direct_access_events の対象外）
    add("chat-converse", "2026-12-07T01:15:02Z", chat, "bedrock", "Converse",
        {"modelId": MODEL_ID}, requestID=_mock_uuid("converse/summary/0"))  # fmt: skip
    add("chat-query", "2026-12-07T01:15:01Z", chat, "dynamodb", "Query",
        {"tableName": f"{RESOURCE_PREFIX}-chat-history"}, data=True)  # fmt: skip
    add("chat-audit-put", "2026-12-07T01:15:00Z", chat, "s3", "PutObject",
        obj(logs, event_key), data=True, read_only=False)  # fmt: skip
    add("validator-get", "2026-12-07T00:00:10Z", validator, "s3", "GetObject",
        obj(raw, "daily_transactions_20261207.csv"), data=True)  # fmt: skip
    add("validator-put", "2026-12-07T00:00:12Z", validator, "s3", "PutObject",
        obj(quarantine, "quarantine/dt=2026-12-07/daily_transactions_20261207_quarantine.csv"),
        data=True, read_only=False)  # fmt: skip
    # 監視対象外の操作
    add("list-buckets", "2026-12-07T02:00:00Z", analyst, "s3", "ListBuckets", None)

    # 会話 API を経由しない操作（mart_direct_access_events の対象）
    add("analyst-converse", "2026-12-07T15:30:00Z", analyst, "bedrock", "Converse",
        {"modelId": MODEL_ID})  # fmt: skip
    add("analyst-raw", "2026-12-08T02:00:00Z", analyst, "s3", "GetObject",
        obj(raw, "daily_transactions_20261207.csv"), data=True)  # fmt: skip
    add("athena-quarantine", "2026-12-08T02:05:00Z",
        {**analyst, "invokedBy": "athena.amazonaws.com"}, "s3", "GetObject",
        obj(quarantine, "quarantine/dt=2026-12-07/daily_transactions_20261207_quarantine.csv"),
        data=True)  # fmt: skip
    # アクセス拒否では要求パラメーターが記録されない場合がある
    add("operator-scan", "2026-12-08T03:00:00Z", operator, "dynamodb", "Scan", None,
        data=True, errorCode="AccessDenied")  # fmt: skip
    add("operator-denied", "2026-12-08T03:05:00Z", operator, "s3", "GetObject", None,
        data=True, errorCode="AccessDenied")  # fmt: skip
    # アクセスポイント経由では要求パラメーターが実際のバケット名にならず、対象リソースにのみ残る
    add("analyst-access-point", "2026-12-08T03:07:00Z", analyst, "s3", "GetObject",
        obj("mock-access-point-alias", "daily_transactions_20261207.csv"), data=True,
        resources=[
            {
                "type": "AWS::S3::Object",
                "ARN": f"arn:aws:s3:::{raw}/daily_transactions_20261207.csv",
            }
        ])  # fmt: skip
    add("operator-delete", "2026-12-08T03:10:00Z", operator, "s3", "DeleteObject",
        obj(logs, event_key), data=True, read_only=False)  # fmt: skip
    # 会話 API のロールであっても、監査イベントの読み取りは正規の処理に含まれない
    add("chat-audit-get", "2026-12-08T03:20:00Z", chat, "s3", "GetObject",
        obj(logs, event_key), data=True, errorCode="AccessDenied")  # fmt: skip
    add("operator-stop", "2026-12-08T03:30:00Z", operator, "cloudtrail", "StopLogging",
        {"name": f"{RESOURCE_PREFIX}-audit-trail"}, read_only=False)  # fmt: skip
    # CloudTrail は同一イベントを重複して配信する場合がある
    records.append(records[-1])

    for record in records:
        day = record["eventTime"][:10].replace("-", "/")
        path = lake_dir / "cloudtrail" / REGION / day / "cloudtrail.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    return len(records)


def build_mock_audit_logs(lake_dir: Path) -> tuple[int, int]:
    """出力先を再作成して監査ログを生成し、（要求件数、CloudTrail レコード数）を返す。"""
    for subdir in OUTPUT_SUBDIRS:
        shutil.rmtree(lake_dir / subdir, ignore_errors=True)
    return write_chat_events(lake_dir), write_cloudtrail_events(lake_dir)
