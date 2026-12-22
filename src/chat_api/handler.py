"""マルチユーザー会話 API 用 AWS Lambda ハンドラ（API Gateway HTTP API ペイロード 2.0）。

- 利用者識別子は API Gateway の JWT オーソライザーで検証済みのクレーム sub のみから取得し、
  リクエストボディやクエリ文字列の user_id は一切採用しない（IDOR 対策）。
- 完全ステートレス設計とし、AWS クライアント・設定値・会話履歴をモジュールレベルに保持しない。
- 入力・出力の双方に Bedrock Guardrail を適用し、遮断時は会話履歴へ保存せず
  SNS で日本語アラートを通知する。
- Athena 設定（ATHENA_WORKGROUP・ATHENA_DATABASE）がある場合は、固定の照会ツールを
  Converse の tool use で提供し、集計済み監査データに基づく回答を生成する。
- 受信時と完了時に、本文を含まない監査イベントを S3 へ記録する。
  記録できない場合は回答を返さない（フェイルクローズ）。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

from chat_api.assistant import (
    REQUEST_BUDGET_SECONDS,
    Deadline,
    build_conversation,
    generate_reply,
)
from chat_api.audit import (
    OUTCOME_ANSWERED,
    OUTCOME_BLOCKED_INPUT,
    OUTCOME_BLOCKED_OUTPUT,
    OUTCOME_ERROR,
    OUTCOME_HISTORY_RETURNED,
    OUTCOME_INVALID_REQUEST,
    OUTCOME_UNAVAILABLE,
    UNKNOWN,
    AuditLogWriter,
    ModelUsage,
    RequestAudit,
)
from chat_api.guardrail import SOURCE_INPUT, SOURCE_OUTPUT, GuardrailResult, apply_guardrail
from chat_api.history import ROLE_ASSISTANT, ROLE_USER, ChatHistoryRepository
from chat_api.tools import ATHENA_CLIENT_CONFIG, AthenaToolExecutor, AthenaToolSettings

LOGGER = logging.getLogger(__name__)

ROUTE_POST_CHAT = "POST /chat"
ROUTE_GET_MESSAGES = "GET /sessions/{session_id}/messages"
_ROUTES = frozenset({ROUTE_POST_CHAT, ROUTE_GET_MESSAGES})

MAX_MESSAGE_LENGTH = 2000
HISTORY_CONTEXT_LIMIT = 10
DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 100

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")

# タイムアウト予算（Lambda 29 秒・API Gateway 統合上限 30 秒以内に日本語の応答を返却するため）
# - リクエスト全体の処理期限 REQUEST_BUDGET_SECONDS（27 秒、
#   Lambda の残り時間がより短い場合はそちらを優先）
# - ApplyGuardrail：接続 2 秒 + 読取 3 秒、再試行なし → 最大 5 秒 × 2 回（入力・出力）
# - Converse     ：接続 2 秒 + 読取 10 秒、再試行なし → 1 回最大 12 秒
# - Athena 照会  ：1 回最大 8 秒（API 呼び出しは 1 回最悪 2 秒・再試行なし。最悪所要時間で
#   期限内に完了できる場合のみ各呼び出しを開始し、期限超過時は時間が残る場合のみクエリを停止）
# tool use ループは、各モデル呼び出しの前に
# 「Converse 最悪所要時間 + 出力側 Guardrail・保存の確保時間」が残っていることを確認し、
# 不足する場合は照会を打ち切って日本語の案内文を回答とする（chat_api.assistant）
# Interface Endpoint 無効時（デモ時以外）は接続タイムアウト 2 秒で即座に 503 を返却する
# Lambda の残り時間から差し引く安全余裕（完了イベントの記録 最大 1.5 秒 + 応答の直列化）
LAMBDA_SAFETY_MARGIN_SECONDS = 2.0
_GUARDRAIL_CLIENT_CONFIG = Config(
    connect_timeout=2,
    read_timeout=3,
    retries={"mode": "standard", "total_max_attempts": 1},
)
_CONVERSE_CLIENT_CONFIG = Config(
    connect_timeout=2,
    read_timeout=10,
    retries={"mode": "standard", "total_max_attempts": 1},
)
_SUPPORT_CLIENT_CONFIG = Config(
    connect_timeout=2,
    read_timeout=3,
    retries={"mode": "standard", "total_max_attempts": 2},
)
# 監査イベントの記録：接続 0.5 秒 + 読取 1 秒、再試行なし → 1 回最大 1.5 秒。
# 完了イベントは処理期限後の安全余裕（LAMBDA_SAFETY_MARGIN_SECONDS）内で記録し、
# 照会ツールに与える時間を減らさない
_AUDIT_CLIENT_CONFIG = Config(
    connect_timeout=0.5,
    read_timeout=1,
    retries={"mode": "standard", "total_max_attempts": 1},
)

_UNAVAILABLE_ERROR_CODES = frozenset(
    {"ThrottlingException", "ServiceUnavailableException", "ModelNotReadyException"}
)
_CONNECTION_ERRORS = (
    EndpointConnectionError,
    ConnectTimeoutError,
    ReadTimeoutError,
    ConnectionClosedError,
)

# SNS の Subject は AWS 仕様により ASCII 文字のみ受け付けるため英語表記とし、本文を日本語とする
_ALERT_SUBJECT = "[Compliance Alert] Bedrock Guardrail blocked a chat request"


class BedrockUnavailableError(Exception):
    """Bedrock への接続不可・一時的な過負荷を表す例外。"""


@dataclass(frozen=True)
class ChatSettings:
    """環境変数から読み込む会話 API の設定値。"""

    table_name: str
    ttl_attribute_name: str
    retention_days: int
    model_id: str
    guardrail_id: str
    guardrail_version: str
    # 出力評価用 Guardrail は拒否トピックを持たない（正当な AML 解説を含む応答の誤遮断防止）
    output_guardrail_id: str
    output_guardrail_version: str
    alert_topic_arn: str
    # 監査イベントの記録先（未設定のまま回答を返さないよう必須とする）
    audit_log_bucket: str
    # 照会ツールの実行先（両方が設定された場合のみツールを有効化する）
    athena_workgroup: str = ""
    athena_database: str = ""

    @property
    def tools_enabled(self) -> bool:
        """Athena 照会ツールを提供するか（ワークグループとデータベースの双方が設定済み）。"""
        return bool(self.athena_workgroup and self.athena_database)

    @classmethod
    def from_env(cls) -> ChatSettings:
        """必須環境変数を読み込み、未設定の場合は例外を送出する。"""
        required = {
            "table_name": "CHAT_TABLE_NAME",
            "ttl_attribute_name": "TTL_ATTRIBUTE_NAME",
            "retention_days": "MESSAGE_RETENTION_DAYS",
            "model_id": "BEDROCK_MODEL_ID",
            "guardrail_id": "GUARDRAIL_ID",
            "guardrail_version": "GUARDRAIL_VERSION",
            "output_guardrail_id": "OUTPUT_GUARDRAIL_ID",
            "output_guardrail_version": "OUTPUT_GUARDRAIL_VERSION",
            "alert_topic_arn": "ALERT_TOPIC_ARN",
            "audit_log_bucket": "AUDIT_LOG_BUCKET",
        }
        values = {field: os.environ.get(name, "").strip() for field, name in required.items()}
        missing = [required[field] for field, value in values.items() if not value]
        if missing:
            raise RuntimeError(f"必須環境変数が未設定です: {', '.join(missing)}")
        return cls(
            table_name=values["table_name"],
            ttl_attribute_name=values["ttl_attribute_name"],
            retention_days=int(values["retention_days"]),
            model_id=values["model_id"],
            guardrail_id=values["guardrail_id"],
            guardrail_version=values["guardrail_version"],
            output_guardrail_id=values["output_guardrail_id"],
            output_guardrail_version=values["output_guardrail_version"],
            alert_topic_arn=values["alert_topic_arn"],
            audit_log_bucket=values["audit_log_bucket"],
            athena_workgroup=os.environ.get("ATHENA_WORKGROUP", "").strip(),
            athena_database=os.environ.get("ATHENA_DATABASE", "").strip(),
        )


@dataclass(frozen=True)
class AwsClients:
    """リクエスト単位で生成する AWS クライアント群（テスト時は Mock を注入）。"""

    table: Any
    bedrock: Any
    sns: Any
    audit_s3: Any
    guardrail: Any = None
    athena: Any = None

    @property
    def guardrail_client(self) -> Any:
        """ApplyGuardrail 用クライアント（未指定時は Converse 用クライアントを共用する）。"""
        return self.guardrail if self.guardrail is not None else self.bedrock


def _create_clients(settings: ChatSettings) -> AwsClients:
    """グローバルキャッシュを避け、リクエスト単位で AWS クライアントを生成する。"""
    dynamodb = boto3.resource("dynamodb", config=_SUPPORT_CLIENT_CONFIG)
    return AwsClients(
        table=dynamodb.Table(settings.table_name),
        bedrock=boto3.client("bedrock-runtime", config=_CONVERSE_CLIENT_CONFIG),
        sns=boto3.client("sns", config=_SUPPORT_CLIENT_CONFIG),
        audit_s3=boto3.client("s3", config=_AUDIT_CLIENT_CONFIG),
        guardrail=boto3.client("bedrock-runtime", config=_GUARDRAIL_CLIENT_CONFIG),
        athena=(
            boto3.client("athena", config=ATHENA_CLIENT_CONFIG) if settings.tools_enabled else None
        ),
    )


def _response(status_code: int, payload: dict[str, Any]) -> dict[str, Any]:
    """API Gateway HTTP API 形式の JSON 応答を生成する。"""
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
        },
        "body": json.dumps(payload, ensure_ascii=False),
    }


def _error(status_code: int, message: str) -> dict[str, Any]:
    """日本語エラーメッセージ付きの応答を生成する。"""
    return _response(status_code, {"error": message})


def _extract_user_id(event: dict[str, Any]) -> str | None:
    """JWT オーソライザーで検証済みのクレーム sub を利用者識別子として取り出す。"""
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    sub = str(claims.get("sub", "")).strip()
    return sub or None


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    """リクエストボディを JSON として解析する（Base64 エンコード時は復号する）。"""
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    body = json.loads(raw) if raw else {}
    if not isinstance(body, dict):
        raise ValueError("リクエストボディは JSON オブジェクトで指定してください。")
    return body


def _is_valid_session_id(session_id: str) -> bool:
    """セッション ID が英数字・ハイフン 8〜64 文字であるかを検証する。"""
    return bool(_SESSION_ID_RE.match(session_id))


def _publish_alert(
    clients: AwsClients,
    settings: ChatSettings,
    user_id: str,
    session_id: str,
    source: str,
    result: GuardrailResult,
) -> None:
    """Guardrail 遮断を SNS で日本語通知する（本文に利用者の入力内容・モデル出力は含めない）。"""
    direction = "利用者入力" if source == SOURCE_INPUT else "モデル応答"
    categories = "、".join(result.blocked_categories) or "不明"
    message = (
        "【コンプライアンス警告】Bedrock Guardrail により会話リクエストを遮断しました。\n"
        f"検知箇所：{direction}\n"
        f"検知種別：{categories}\n"
        f"利用者識別子（sub）：{user_id}\n"
        f"セッション ID：{session_id}\n"
        f"検知日時（UTC）：{datetime.now(UTC).isoformat(timespec='seconds')}\n"
        "※ 個人情報保護のため、入力内容および応答内容は本通知に含めていません。"
    )
    try:
        clients.sns.publish(
            TopicArn=settings.alert_topic_arn,
            Subject=_ALERT_SUBJECT,
            Message=message,
        )
    except (ClientError, *_CONNECTION_ERRORS):
        # 通知失敗で利用者への応答を妨げないよう、警告ログのみ出力して処理を継続する
        LOGGER.warning("SNS アラート通知に失敗しました: session_id=%s", session_id, exc_info=True)


def _call_bedrock(func: Any, *args: Any, **kwargs: Any) -> Any:
    """Bedrock 呼び出しの接続不可・過負荷を BedrockUnavailableError へ変換する。"""
    try:
        return func(*args, **kwargs)
    except _CONNECTION_ERRORS as exc:
        raise BedrockUnavailableError(str(exc)) from exc
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _UNAVAILABLE_ERROR_CODES:
            raise BedrockUnavailableError(code) from exc
        raise


def _build_tool_executor(
    settings: ChatSettings, clients: AwsClients, usage: ModelUsage
) -> AthenaToolExecutor | None:
    """Athena 設定とクライアントがそろっている場合のみ照会ツール実行器を生成する。"""
    if not settings.tools_enabled or clients.athena is None:
        return None
    return AthenaToolExecutor(
        clients.athena,
        AthenaToolSettings(workgroup=settings.athena_workgroup, database=settings.athena_database),
        tool_calls=usage.tool_calls,
    )


def _handle_post_chat(
    event: dict[str, Any],
    user_id: str,
    settings: ChatSettings,
    clients: AwsClients,
    deadline: Deadline,
    audit: RequestAudit,
) -> dict[str, Any]:
    """利用者の相談に Guardrail 適用済みのモデル応答を返し、会話履歴へ保存する。"""
    audit.outcome = OUTCOME_INVALID_REQUEST
    try:
        body = _parse_body(event)
    except (ValueError, UnicodeDecodeError):
        return _error(
            400, "リクエストボディの形式が不正です（JSON オブジェクトで指定してください）。"
        )

    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        return _error(400, "message は必須です。")
    message = message.strip()
    audit.message_length = len(message)
    if len(message) > MAX_MESSAGE_LENGTH:
        return _error(400, f"message は {MAX_MESSAGE_LENGTH} 文字以内で指定してください。")

    session_id = body.get("session_id") or str(uuid.uuid4())
    if not isinstance(session_id, str) or not _is_valid_session_id(session_id):
        return _error(400, "session_id は英数字・ハイフン 8〜64 文字で指定してください。")
    audit.session_id = session_id
    # 以降で例外が発生した場合に入力検証エラーと誤認されないよう、結果区分を戻す
    audit.outcome = OUTCOME_ERROR

    # 1. 入力側 Guardrail（高機密情報・プロンプトインジェクションは遮断、一般 PII はマスキング）
    input_check = _call_bedrock(
        apply_guardrail,
        clients.guardrail_client,
        settings.guardrail_id,
        settings.guardrail_version,
        SOURCE_INPUT,
        message,
    )
    audit.input_guardrail = f"{settings.guardrail_id}:{settings.guardrail_version}"
    audit.input_masked = input_check.intervened and not input_check.blocked
    if input_check.blocked:
        audit.outcome = OUTCOME_BLOCKED_INPUT
        audit.blocked_categories = input_check.blocked_categories
        LOGGER.warning(
            "入力を Guardrail で遮断しました: session_id=%s, categories=%s",
            session_id,
            input_check.blocked_categories,
        )
        _publish_alert(clients, settings, user_id, session_id, SOURCE_INPUT, input_check)
        return _response(
            200,
            {"session_id": session_id, "blocked": True, "reply": input_check.text},
        )

    repository = ChatHistoryRepository(
        table=clients.table,
        ttl_attribute_name=settings.ttl_attribute_name,
        retention_days=settings.retention_days,
    )

    # 2. 直近の会話履歴（本人のパーティションのみ）とマスキング済み入力でモデル応答を生成
    history = repository.list_messages(user_id, session_id, limit=HISTORY_CONTEXT_LIMIT)
    conversation = build_conversation(history, input_check.text)
    user_created_at = datetime.now(UTC)
    raw_reply = _call_bedrock(
        generate_reply,
        clients.bedrock,
        settings.model_id,
        conversation,
        tool_executor=_build_tool_executor(settings, clients, audit.usage),
        deadline=deadline,
        usage=audit.usage,
    )

    # 3. 出力側 Guardrail（不適切な応答・個人情報の混入を遮断またはマスキング）
    output_check = _call_bedrock(
        apply_guardrail,
        clients.guardrail_client,
        settings.output_guardrail_id,
        settings.output_guardrail_version,
        SOURCE_OUTPUT,
        raw_reply,
    )
    audit.output_guardrail = f"{settings.output_guardrail_id}:{settings.output_guardrail_version}"
    audit.output_masked = output_check.intervened and not output_check.blocked
    if output_check.blocked:
        audit.outcome = OUTCOME_BLOCKED_OUTPUT
        audit.blocked_categories = output_check.blocked_categories
        LOGGER.warning(
            "応答を Guardrail で遮断しました: session_id=%s, categories=%s",
            session_id,
            output_check.blocked_categories,
        )
        _publish_alert(clients, settings, user_id, session_id, SOURCE_OUTPUT, output_check)
        return _response(
            200,
            {"session_id": session_id, "blocked": True, "reply": output_check.text},
        )

    # 4. マスキング済みテキストのみを会話履歴へ保存（生の個人情報は保存しない）
    repository.put_message(user_id, session_id, ROLE_USER, input_check.text, user_created_at)
    repository.put_message(
        user_id, session_id, ROLE_ASSISTANT, output_check.text, datetime.now(UTC)
    )
    audit.outcome = OUTCOME_ANSWERED

    return _response(
        200,
        {
            "session_id": session_id,
            "blocked": False,
            "masked": input_check.intervened or output_check.intervened,
            "reply": output_check.text,
        },
    )


def _handle_get_messages(
    event: dict[str, Any],
    user_id: str,
    settings: ChatSettings,
    clients: AwsClients,
    audit: RequestAudit,
) -> dict[str, Any]:
    """認証済み利用者本人のセッションに属する会話履歴を時系列で返す。"""
    audit.outcome = OUTCOME_INVALID_REQUEST
    session_id = str((event.get("pathParameters") or {}).get("session_id", ""))
    if not _is_valid_session_id(session_id):
        return _error(400, "session_id は英数字・ハイフン 8〜64 文字で指定してください。")
    audit.session_id = session_id

    limit_raw = str((event.get("queryStringParameters") or {}).get("limit", DEFAULT_LIST_LIMIT))
    if not limit_raw.isdigit() or not 1 <= int(limit_raw) <= MAX_LIST_LIMIT:
        return _error(400, f"limit は 1〜{MAX_LIST_LIMIT} の整数で指定してください。")
    audit.outcome = OUTCOME_ERROR

    repository = ChatHistoryRepository(
        table=clients.table,
        ttl_attribute_name=settings.ttl_attribute_name,
        retention_days=settings.retention_days,
    )
    messages = repository.list_messages(user_id, session_id, limit=int(limit_raw))
    audit.outcome = OUTCOME_HISTORY_RETURNED
    return _response(
        200,
        {
            "session_id": session_id,
            "messages": [
                {"role": m.role, "content": m.content, "created_at": m.created_at} for m in messages
            ],
        },
    )


def _new_request_audit(event: dict[str, Any], user_id: str) -> RequestAudit:
    """監査情報を初期化する（API Gateway を経由しない直接呼び出しは direct- で識別する）。"""
    request_id = str(event.get("requestContext", {}).get("requestId") or "")
    route_key = event.get("routeKey")
    return RequestAudit(
        request_id=request_id or f"direct-{uuid.uuid4()}",
        user_sub=user_id,
        route=route_key if route_key in _ROUTES else UNKNOWN,
    )


def handle_request(
    event: dict[str, Any],
    settings: ChatSettings,
    clients: AwsClients,
    deadline: Deadline | None = None,
) -> dict[str, Any]:
    """要求を処理し、受信・完了の監査イベントを記録できた場合のみ応答を返す。"""
    deadline = deadline or Deadline(REQUEST_BUDGET_SECONDS)
    user_id = _extract_user_id(event)
    if user_id is None:
        return _error(401, "認証情報が確認できません。再度ログインしてください。")

    audit = _new_request_audit(event, user_id)
    writer = AuditLogWriter(clients.audit_s3, settings.audit_log_bucket)
    try:
        writer.write_received(audit)
        response = _route_request(event, user_id, settings, clients, deadline, audit)
        writer.write_completed(audit, response["statusCode"])
    except Exception:
        # _route_request は例外を応答へ変換するため、ここに到達するのは監査イベントの記録失敗のみ
        LOGGER.exception("監査イベントを記録できません: request_id=%s", audit.request_id)
        return _error(500, "システムエラーが発生しました。システム管理者へお問い合わせください。")
    return response


def _route_request(
    event: dict[str, Any],
    user_id: str,
    settings: ChatSettings,
    clients: AwsClients,
    deadline: Deadline,
    audit: RequestAudit,
) -> dict[str, Any]:
    """ルートキーに応じて各処理へ振り分け、例外を日本語エラー応答へ変換する。"""
    route_key = event.get("routeKey")
    try:
        if route_key == ROUTE_POST_CHAT:
            return _handle_post_chat(event, user_id, settings, clients, deadline, audit)
        if route_key == ROUTE_GET_MESSAGES:
            return _handle_get_messages(event, user_id, settings, clients, audit)
        audit.outcome = OUTCOME_INVALID_REQUEST
        return _error(404, "指定された API は存在しません。")
    except BedrockUnavailableError:
        audit.outcome = OUTCOME_UNAVAILABLE
        LOGGER.warning("Bedrock へ接続できません（Interface Endpoint 無効の可能性）", exc_info=True)
        return _error(
            503,
            "生成 AI サービスに一時的に接続できません。"
            "時間をおいて再度お試しいただくか、システム管理者へお問い合わせください。",
        )
    except Exception:
        audit.outcome = OUTCOME_ERROR
        LOGGER.exception("会話 API の処理中に予期しないエラーが発生しました: route=%s", route_key)
        return _error(500, "システムエラーが発生しました。システム管理者へお問い合わせください。")


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """API Gateway HTTP API から呼び出される会話 API のエントリポイント。"""
    budget = REQUEST_BUDGET_SECONDS
    remaining_ms = getattr(context, "get_remaining_time_in_millis", None)
    if callable(remaining_ms):
        budget = min(budget, remaining_ms() / 1000 - LAMBDA_SAFETY_MARGIN_SECONDS)
    deadline = Deadline(budget)
    settings = ChatSettings.from_env()
    return handle_request(event, settings, _create_clients(settings), deadline)
