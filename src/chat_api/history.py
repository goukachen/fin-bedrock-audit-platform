"""マルチユーザー会話履歴の DynamoDB 読み書きモジュール。

パーティションキーには API Gateway で検証済みの JWT クレーム（sub）由来の user_id を必ず含め、
利用者間で会話履歴が混在・参照されること（IDOR）を構造的に防止する。
本モジュールはモジュールレベルの可変状態を一切保持しない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from boto3.dynamodb.conditions import Key

ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
_ALLOWED_ROLES = frozenset({ROLE_USER, ROLE_ASSISTANT})


def build_partition_key(user_id: str, session_id: str) -> str:
    """認証済み user_id とセッション ID から会話履歴のパーティションキーを生成する。"""
    if not user_id or not session_id:
        raise ValueError("user_id および session_id は必須です。")
    return f"USER#{user_id}#SESSION#{session_id}"


def build_sort_key(created_at: datetime, role: str) -> str:
    """マイクロ秒精度の ISO 8601 タイムスタンプと発話者種別からソートキーを生成する。"""
    return f"MSG#{created_at.isoformat(timespec='microseconds')}#{role}"


@dataclass(frozen=True)
class ChatMessage:
    """会話履歴 1 件分のメッセージ。"""

    role: str
    content: str
    created_at: str


class ChatHistoryRepository:
    """会話履歴テーブルへの追記・時系列取得を担うリポジトリ（リクエスト単位で生成する）。"""

    def __init__(
        self,
        table: Any,
        ttl_attribute_name: str,
        retention_days: int,
    ) -> None:
        self._table = table
        self._ttl_attribute_name = ttl_attribute_name
        self._retention_days = retention_days

    def put_message(
        self,
        user_id: str,
        session_id: str,
        role: str,
        content: str,
        created_at: datetime,
    ) -> ChatMessage:
        """メッセージを 1 件追記する（同一キーの上書きは条件式で禁止）。"""
        if role not in _ALLOWED_ROLES:
            raise ValueError(f"未対応の発話者種別です: {role}")

        expires_at = int((created_at + timedelta(days=self._retention_days)).timestamp())
        created_at_iso = created_at.isoformat(timespec="microseconds")
        self._table.put_item(
            Item={
                "pk": build_partition_key(user_id, session_id),
                "sk": build_sort_key(created_at, role),
                "role": role,
                "content": content,
                "created_at": created_at_iso,
                self._ttl_attribute_name: expires_at,
            },
            ConditionExpression="attribute_not_exists(pk) AND attribute_not_exists(sk)",
        )
        return ChatMessage(role=role, content=content, created_at=created_at_iso)

    def list_messages(self, user_id: str, session_id: str, limit: int) -> list[ChatMessage]:
        """指定セッションの直近 limit 件を古い順で返す（他利用者のパーティションは参照不可）。"""
        response = self._table.query(
            KeyConditionExpression=Key("pk").eq(build_partition_key(user_id, session_id))
            & Key("sk").begins_with("MSG#"),
            ScanIndexForward=False,
            Limit=limit,
        )
        items = list(reversed(response.get("Items", [])))
        return [
            ChatMessage(
                role=str(item["role"]),
                content=str(item["content"]),
                created_at=str(item["created_at"]),
            )
            for item in items
            if item.get("role") in _ALLOWED_ROLES
        ]
