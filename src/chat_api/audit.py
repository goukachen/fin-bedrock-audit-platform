"""会話 API の利用証跡（監査イベント）を S3 へ記録するモジュール。

- 1 リクエストにつき受信時（request_received）と完了時（request_completed）の 2 件を記録する。
  受信のみで完了がない要求は、タイムアウトや異常終了として後から検知できる。
- 利用者の入力、モデルの応答、照会結果、Guardrail の検知値、例外メッセージは記録しない。
  ツール引数は検証を通過した値のみを記録する。
- 記録対象はリクエスト単位のインスタンスに集約し、モジュールレベルに状態を保持しない。
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

SCHEMA_VERSION = "1.0"
EVENT_PREFIX = "chat_events"
# 未定義のルート・ツール名の記録値（利用者・モデルが生成した任意の文字列を残さないため）
UNKNOWN = "unknown"

OUTCOME_ANSWERED = "answered"
OUTCOME_BLOCKED_INPUT = "blocked_input"
OUTCOME_BLOCKED_OUTPUT = "blocked_output"
OUTCOME_HISTORY_RETURNED = "history_returned"
OUTCOME_INVALID_REQUEST = "invalid_request"
OUTCOME_UNAVAILABLE = "unavailable"
OUTCOME_ERROR = "error"

TOOL_SUCCEEDED = "succeeded"
TOOL_REJECTED = "rejected"
TOOL_FAILED = "failed"
TOOL_TIMED_OUT = "timed_out"

# パーティション日付の基準（日本時間、夏時間なし）
_JST = timezone(timedelta(hours=9), name="JST")


@dataclass
class ToolCallRecord:
    """照会ツール 1 回分の実行記録（照会結果の内容は含めない）。"""

    name: str
    arguments: dict[str, Any] | None = None
    # 想定外の例外で中断した場合も成功と誤認されないよう、既定値を失敗とする
    status: str = TOOL_FAILED
    row_count: int | None = None
    query_execution_ids: list[str] = field(default_factory=list)


@dataclass
class ModelUsage:
    """1 リクエスト内のモデル呼び出しとツール実行の記録。

    処理途中で例外が発生しても、それまでの照会の事実を失わないよう、
    戻り値ではなく呼び出し元が保持するインスタンスへ逐次追記する。
    """

    model_id: str | None = None
    converse_request_ids: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: list[ToolCallRecord] = field(default_factory=list)

    def add_response(self, response: dict[str, Any]) -> None:
        """Converse の応答（またはエラー応答）からリクエスト ID とトークン数を加算する。"""
        request_id = response.get("ResponseMetadata", {}).get("RequestId")
        if request_id:
            self.converse_request_ids.append(str(request_id))
        usage = response.get("usage", {})
        self.input_tokens += int(usage.get("inputTokens", 0))
        self.output_tokens += int(usage.get("outputTokens", 0))


@dataclass
class RequestAudit:
    """1 リクエスト分の監査情報（処理の進行に応じてハンドラが追記する）。"""

    request_id: str
    user_sub: str
    route: str
    received_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started: float = field(default_factory=time.monotonic)
    session_id: str | None = None
    outcome: str = OUTCOME_ERROR
    message_length: int | None = None
    # None は Guardrail を適用していないことを示す
    input_masked: bool | None = None
    output_masked: bool | None = None
    blocked_categories: list[str] = field(default_factory=list)
    input_guardrail: str | None = None
    output_guardrail: str | None = None
    usage: ModelUsage = field(default_factory=ModelUsage)


def build_event_key(request_id: str, received_at: datetime, suffix: str) -> str:
    """監査イベントの S3 キーを生成する（受信・完了とも受信日時の JST 日付で区分する）。"""
    partition_date = received_at.astimezone(_JST).date().isoformat()
    return f"{EVENT_PREFIX}/dt={partition_date}/{quote(request_id, safe='')}_{suffix}.json"


class AuditLogWriter:
    """監査イベントを S3 へ書き込む。失敗時は例外を送出し、処理継続の可否は呼び出し元が判断する。"""

    def __init__(self, s3_client: Any, bucket: str) -> None:
        self._s3 = s3_client
        self._bucket = bucket

    def write_received(self, audit: RequestAudit) -> None:
        """受信イベントを記録する。"""
        self._put(audit, "received", audit.received_at, {})

    def write_completed(self, audit: RequestAudit, http_status: int) -> None:
        """完了イベント（結果区分・モデル利用・ツール実行）を記録する。"""
        self._put(
            audit,
            "completed",
            datetime.now(UTC),
            {
                "session_id": audit.session_id,
                "outcome": audit.outcome,
                "http_status": http_status,
                "latency_ms": round((time.monotonic() - audit.started) * 1000),
                "message_length": audit.message_length,
                "input_masked": audit.input_masked,
                "output_masked": audit.output_masked,
                "blocked_categories": audit.blocked_categories,
                "input_guardrail": audit.input_guardrail,
                "output_guardrail": audit.output_guardrail,
                **asdict(audit.usage),
            },
        )

    def _put(
        self, audit: RequestAudit, suffix: str, occurred_at: datetime, details: dict[str, Any]
    ) -> None:
        event = {
            "schema_version": SCHEMA_VERSION,
            "event_type": f"request_{suffix}",
            "request_id": audit.request_id,
            "occurred_at": occurred_at.isoformat(timespec="milliseconds"),
            "user_sub": audit.user_sub,
            "route": audit.route,
            **details,
        }
        # 記録済みイベントの上書きを防ぐため、同一キーが存在しない場合のみ書き込む
        self._s3.put_object(
            Bucket=self._bucket,
            Key=build_event_key(audit.request_id, audit.received_at, suffix),
            Body=(json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"),
            ContentType="application/json",
            IfNoneMatch="*",
        )
