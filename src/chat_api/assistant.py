"""Bedrock Converse API による監査相談応答生成モジュール。

Converse API はモデル非依存の共通リクエスト形式のため、
Claude Haiku 5.5 と Amazon Nova Lite の切替をコード変更なしで実現できる。
Claude Haiku 5.5 は temperature 等のサンプリング値の変更を受け付けない（400 エラー）ため指定しない。
"""

from __future__ import annotations

from typing import Any

from chat_api.history import ROLE_ASSISTANT, ROLE_USER, ChatMessage

SYSTEM_PROMPT = (
    "あなたは日本の金融機関に所属するコンプライアンス監査担当者を支援するアシスタントです。"
    "取引データの監査観点、マネー・ローンダリング対策、個人情報保護に関する質問に、"
    "日本語で簡潔かつ正確に回答してください。"
    "確証のない事項は推測で断定せず、その旨を明示してください。"
    "個人を特定できる情報（氏名・電話番号・カード番号など）を回答に含めないでください。"
)

# Claude Haiku 5.5 は既定で思考（adaptive thinking）が有効なため、思考分を含めた出力上限とする
DEFAULT_MAX_TOKENS = 2048
TRUNCATED_NOTICE = "\n\n（回答が長いため途中で終了しました。質問を分けて再度お尋ねください。）"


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


def generate_reply(
    bedrock_client: Any,
    model_id: str,
    messages: list[dict[str, Any]],
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> str:
    """Converse API でモデル応答テキストを生成する。"""
    response = bedrock_client.converse(
        modelId=model_id,
        system=[{"text": SYSTEM_PROMPT}],
        messages=messages,
        inferenceConfig={"maxTokens": max_tokens},
    )
    content = response.get("output", {}).get("message", {}).get("content", [])
    reply = "".join(str(block.get("text", "")) for block in content if "text" in block)
    if not reply.strip():
        raise RuntimeError("モデル応答にテキストが含まれていません。")
    # 最大トークン数到達で途中終了した回答は、完結した回答と誤認されないよう末尾に明示する
    if response.get("stopReason") == "max_tokens":
        reply += TRUNCATED_NOTICE
    return reply
