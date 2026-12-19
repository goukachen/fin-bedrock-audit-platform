"""Bedrock Guardrails（ApplyGuardrail API）による入出力テキスト検査モジュール。

モデル呼び出しの前後で独立して Guardrail を適用し、
- 高機密情報・プロンプトインジェクション等の BLOCK 判定時は処理を中止
- 氏名・電話番号等の ANONYMIZE 判定時はマスキング済みテキストのみを後続処理・保存に使用
することで、生の個人情報がモデル入力や会話履歴へ残らない設計とする。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SOURCE_INPUT = "INPUT"
SOURCE_OUTPUT = "OUTPUT"
_INTERVENED = "GUARDRAIL_INTERVENED"
_BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class GuardrailResult:
    """Guardrail 検査結果。"""

    blocked: bool
    intervened: bool
    text: str
    blocked_categories: list[str] = field(default_factory=list)


_UNSPECIFIED_CATEGORY = "UNSPECIFIED"
_DENIED_TOPIC_TYPE = "DENY"


class GuardrailResponseError(RuntimeError):
    """Guardrail 介入時に出力テキストが返らなかった場合の例外（フェイルクローズ用）。"""


def _collect_blocked_categories(node: Any, found: list[str]) -> None:
    """評価結果（assessments）を再帰的に走査し、BLOCKED 判定となった検知種別名を収集する。

    拒否トピック（topicPolicy.topics）は type が一律 DENY のため、トピック名を採用する。
    カスタム単語一致（wordPolicy.customWords）など type / name を持たない遮断結果も
    検知漏れとしないよう、ラベル不明の場合は UNSPECIFIED として記録する。
    検知値（match）は個人情報を含み得るため収集しない。
    """
    if isinstance(node, dict):
        if node.get("action") == _BLOCKED:
            if node.get("type") == _DENIED_TOPIC_TYPE and node.get("name"):
                label = str(node["name"])
            else:
                label = str(node.get("type") or node.get("name") or _UNSPECIFIED_CATEGORY)
            if label not in found:
                found.append(label)
        for value in node.values():
            _collect_blocked_categories(value, found)
    elif isinstance(node, list):
        for value in node:
            _collect_blocked_categories(value, found)


def apply_guardrail(
    bedrock_client: Any,
    guardrail_id: str,
    guardrail_version: str,
    source: str,
    text: str,
) -> GuardrailResult:
    """テキストへ Guardrail を適用し、遮断有無とマスキング後テキストを返す。"""
    response = bedrock_client.apply_guardrail(
        guardrailIdentifier=guardrail_id,
        guardrailVersion=guardrail_version,
        source=source,
        content=[{"text": {"text": text}}],
    )

    intervened = response.get("action") == _INTERVENED
    if not intervened:
        return GuardrailResult(blocked=False, intervened=False, text=text)

    # 介入時に出力テキストが欠落していれば、未マスキングの原文で継続しない（フェイルクローズ）
    outputs = response.get("outputs") or []
    output_text = "".join(str(o.get("text", "")) for o in outputs)
    if not output_text:
        raise GuardrailResponseError("Guardrail の介入結果に出力テキストが含まれていません。")

    categories: list[str] = []
    _collect_blocked_categories(response.get("assessments") or [], categories)

    return GuardrailResult(
        blocked=bool(categories),
        intervened=True,
        text=output_text,
        blocked_categories=categories,
    )
