"""Bedrock Converse API による監査相談応答生成モジュール。

Converse API はモデル非依存の共通リクエスト形式のため、
Claude Haiku 4.5・Claude Haiku 5.5・Amazon Nova Lite の切替をコード変更なしで実現できる。
Claude Haiku 5.5 は temperature 等のサンプリング値の変更を受け付けない（400 エラー）ため、
いずれのモデルでも指定しない。

照会ツール（chat_api.tools）が指定された場合は tool use ループを実行し、
モデルが要求した固定ツールの結果（集計済み監査データ）を踏まえて最終回答を生成する。
ループは最大 MAX_TOOL_ROUNDS 回とし、Lambda のタイムアウト内に収まるよう残り時間で打ち切る。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any, Protocol

from botocore.exceptions import ClientError

from chat_api.audit import TOOL_REJECTED, ModelUsage
from chat_api.history import ROLE_ASSISTANT, ROLE_USER, ChatMessage
from chat_api.tools import new_tool_call_record

LOGGER = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "あなたは日本の金融機関に所属するコンプライアンス監査担当者を支援するアシスタントです。"
    "取引データの監査観点、マネー・ローンダリング対策、個人情報保護に関する質問に、"
    "日本語で簡潔かつ正確に回答してください。"
    "確証のない事項は推測で断定せず、その旨を明示してください。"
    "個人を特定できる情報（氏名・電話番号・カード番号など）を回答に含めないでください。"
)

TOOL_SYSTEM_PROMPT = (
    "監査データ（取込日付単位の日次集計・要確認取引・隔離理由別件数・口座リスクスコア・"
    "要確認件数の予測）に関する質問には、"
    "必ず提供されたツールで取得した値のみに基づいて回答し、数値を推測で補わないでください。"
    "ツールの引数 date は YYYY-MM-DD 形式で指定してください。"
    "ツール結果に error が含まれる場合や該当データがない場合は、その旨を利用者に伝えてください。"
    "隔離理由別の件数とリスク種別ごとの件数は、1 件の取引が複数に該当すると重複して計上され、"
    "日次集計の頻回取引は取引件数ではなく口座数です。"
    "これらを合計して隔離件数や要確認件数として説明せず、全体の件数が必要な場合は"
    "日次コンプライアンス集計の値、または要確認取引の matched_count（flag_type が any の場合）を"
    "使用してください。"
    "本システムのリスク種別・異常判定の基準（金額・時間帯・件数などの閾値）がツールの説明や結果に"
    "含まれない場合は、一般的な値や推測で補足せず、"
    "問われたときはツールでは確認できない旨を伝えてください。"
    "法令や一般的な監査観点に関する質問には通常どおり回答し、"
    "その内容を本システムの基準として説明しないでください。"
    "口座 ID は伏字のまま扱い、復元を試みないでください。"
    "口座リスクスコアと予測値は要確認の優先順位付けの参考値であり、不正の確定として断定しないでください。"
    "本日の日付（日本時間）は {today} です。"
)

# Claude Haiku 5.5 は既定で思考（adaptive thinking）が有効なため、思考分を含めた出力上限とする
# （Claude Haiku 4.5 は思考を明示的に有効化しない限り使用しないが、同一の上限で問題ない）
DEFAULT_MAX_TOKENS = 2048
TRUNCATED_NOTICE = "\n\n（回答が長いため途中で終了しました。質問を分けて再度お尋ねください。）"

# tool use ループの上限回数（ツール実行を伴うモデル呼び出しの回数）
MAX_TOOL_ROUNDS = 3
# 1 回のモデル応答で実行するツール呼び出しの上限（超過分は実行せずエラー結果を返す）
MAX_TOOL_CALLS_PER_ROUND = 3
# Converse 1 回の最悪所要時間（接続 2 秒 + 読取 10 秒、再試行なし。handler の Config と一致させる）
CONVERSE_WORST_CASE_SECONDS = 12.0
# リクエスト全体の既定の処理期限（Lambda 29 秒・API Gateway 統合上限 30 秒に余裕を持たせる）
REQUEST_BUDGET_SECONDS = 27.0
# 最終回答の生成後に必要な処理（出力側 Guardrail 最大 5 秒 + DynamoDB 保存）の確保時間
FINALIZE_RESERVE_SECONDS = 6.0

# モデル組み込みの安全フィルターで生成が遮断された場合（stopReason=content_filtered）の案内文。
# モデルが返す英語の定型文は利用者へ表示しない
CONTENT_FILTERED_REPLY = (
    "生成 AI の安全フィルターにより、この質問への回答を生成できませんでした。"
    "表現や照会条件を変えて再度お尋ねください。"
)

TOOL_TIME_LIMIT_REPLY = (
    "監査データの照会に時間を要したため、制限時間内に回答を生成できませんでした。"
    "対象日や条件を絞って再度お尋ねください。"
)
TOOL_ROUND_LIMIT_REPLY = (
    "監査データの照会回数が上限に達したため、回答を完了できませんでした。"
    "質問を分けて再度お尋ねください。"
)

# 日本時間（夏時間なし）。Lambda 実行環境のタイムゾーンデータベース有無に依存しないよう
# 固定オフセットとする
JST = timezone(timedelta(hours=9), name="JST")

# Amazon Nova はツール利用時に思考過程を <thinking> タグで出力する場合があるため、
# 最終回答から除去する
_THINKING_TAG_RE = re.compile(r"<thinking>.*?</thinking>", re.DOTALL)


class Deadline:
    """リクエスト全体の処理期限（単調増加時計による残り時間の管理）。"""

    def __init__(self, budget_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._expires_at = clock() + budget_seconds

    def remaining(self) -> float:
        """期限までの残り秒数（期限超過時は 0 以下）。"""
        return self._expires_at - self._clock()


class ToolExecutor(Protocol):
    """tool use ループから呼び出す照会ツール実行器のインターフェース。"""

    @property
    def tool_config(self) -> dict[str, Any]: ...

    def execute(
        self, tool_use_id: str, name: str, tool_input: Any, timeout_seconds: float
    ) -> dict[str, Any]: ...


def build_system_prompt(tools_enabled: bool, today: date) -> list[dict[str, str]]:
    """Converse API の system 指示を組み立てる（ツール有効時は利用方針と本日の日付を追加）。"""
    text = SYSTEM_PROMPT
    if tools_enabled:
        text += TOOL_SYSTEM_PROMPT.format(today=today.isoformat())
    return [{"text": text}]


def build_conversation(history: list[ChatMessage], user_text: str) -> list[dict[str, Any]]:
    """会話履歴と今回の発話から Converse API 用メッセージ列を組み立てる。

    Converse API の制約（先頭は user、user と assistant の交互配置）を満たすよう、
    先頭の assistant 発話を除外し、連続する同一発話者のメッセージは改行で結合する。
    """
    messages: list[dict[str, Any]] = []
    for item in [*history, ChatMessage(role=ROLE_USER, content=user_text, created_at="")]:
        if not messages and item.role == ROLE_ASSISTANT:
            continue
        if messages and messages[-1]["role"] == item.role:
            messages[-1]["content"][0]["text"] += "\n" + item.content
            continue
        messages.append({"role": item.role, "content": [{"text": item.content}]})
    return messages


def _extract_text(content: list[dict[str, Any]]) -> str:
    """応答メッセージからテキストを連結し、思考過程タグを除去する。"""
    text = "".join(str(block.get("text", "")) for block in content if "text" in block)
    return _THINKING_TAG_RE.sub("", text).strip()


def _finalize(response: dict[str, Any], reply: str) -> str:
    if response.get("stopReason") == "content_filtered":
        LOGGER.warning("モデルの安全フィルターにより回答生成が遮断されました")
        return CONTENT_FILTERED_REPLY
    if not reply.strip():
        raise RuntimeError("モデル応答にテキストが含まれていません。")
    # 最大トークン数到達で途中終了した回答は、完結した回答と誤認されないよう末尾に明示する
    if response.get("stopReason") == "max_tokens":
        reply += TRUNCATED_NOTICE
    return reply


def _tool_results(
    tool_uses: list[dict[str, Any]],
    tool_executor: ToolExecutor,
    deadline: Deadline,
    usage: ModelUsage,
) -> list[dict[str, Any]]:
    """モデルが要求した toolUse ごとに toolResult を生成する（要求数と同数を必ず返す）。"""
    results: list[dict[str, Any]] = []
    for index, tool_use in enumerate(tool_uses):
        tool_use_id = str(tool_use.get("toolUseId", ""))
        if index >= MAX_TOOL_CALLS_PER_ROUND:
            usage.tool_calls.append(
                new_tool_call_record(str(tool_use.get("name", "")), TOOL_REJECTED)
            )
            error = {"error": "1 回の応答で実行できるツール数の上限を超えました。"}
            results.append({"toolResult": {"toolUseId": tool_use_id, "content": [{"json": error}]}})
            continue
        # 照会後に次のモデル呼び出しと最終処理を実行できる時間を残す
        timeout = deadline.remaining() - CONVERSE_WORST_CASE_SECONDS - FINALIZE_RESERVE_SECONDS
        results.append(
            tool_executor.execute(
                tool_use_id, str(tool_use.get("name", "")), tool_use.get("input"), timeout
            )
        )
    return results


def _converse(bedrock_client: Any, usage: ModelUsage, **request: Any) -> dict[str, Any]:
    """Converse を呼び出し、監査用の利用記録を追記する（失敗時もリクエスト ID を残す）。"""
    usage.model_id = request["modelId"]
    try:
        response = bedrock_client.converse(**request)
    except ClientError as exc:
        usage.add_response(exc.response)
        raise
    usage.add_response(response)
    return response


def generate_reply(
    bedrock_client: Any,
    model_id: str,
    messages: list[dict[str, Any]],
    max_tokens: int = DEFAULT_MAX_TOKENS,
    tool_executor: ToolExecutor | None = None,
    deadline: Deadline | None = None,
    today: date | None = None,
    usage: ModelUsage | None = None,
) -> str:
    """Converse API でモデル応答テキストを生成する（ツール指定時は tool use ループを実行する）。

    usage を指定した場合は、モデル呼び出しの記録を監査用に追記する。
    """
    usage = usage if usage is not None else ModelUsage()
    system = build_system_prompt(tool_executor is not None, today or datetime.now(JST).date())
    if tool_executor is None:
        response = _converse(
            bedrock_client,
            usage,
            modelId=model_id,
            system=system,
            messages=messages,
            inferenceConfig={"maxTokens": max_tokens},
        )
        content = response.get("output", {}).get("message", {}).get("content", [])
        return _finalize(response, _extract_text(content))

    deadline = deadline or Deadline(REQUEST_BUDGET_SECONDS)
    # 呼び出し元の会話履歴を変更しないよう複製したメッセージ列にツールのやり取りを追記する
    conversation = list(messages)
    tool_rounds = 0
    while True:
        if deadline.remaining() < CONVERSE_WORST_CASE_SECONDS + FINALIZE_RESERVE_SECONDS:
            return TOOL_TIME_LIMIT_REPLY
        response = _converse(
            bedrock_client,
            usage,
            modelId=model_id,
            system=system,
            messages=conversation,
            inferenceConfig={"maxTokens": max_tokens},
            toolConfig=tool_executor.tool_config,
        )
        message = response.get("output", {}).get("message", {})
        content = message.get("content", [])
        tool_uses = [block["toolUse"] for block in content if "toolUse" in block]
        if response.get("stopReason") != "tool_use" or not tool_uses:
            return _finalize(response, _extract_text(content))
        if tool_rounds >= MAX_TOOL_ROUNDS:
            return TOOL_ROUND_LIMIT_REPLY
        tool_rounds += 1
        conversation.append({"role": ROLE_ASSISTANT, "content": content})
        conversation.append(
            {
                "role": ROLE_USER,
                "content": _tool_results(tool_uses, tool_executor, deadline, usage),
            }
        )
