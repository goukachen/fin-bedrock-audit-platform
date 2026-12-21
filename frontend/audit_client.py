"""監査相談 UI のサーバー側クライアント（Cognito 認証・会話 API 呼び出し）。

Streamlit に依存しない純粋なモジュールとし、単体テストで Cognito・HTTP 通信を
置き換えられるようにする。
- 認証は Cognito の USER_PASSWORD_AUTH をサーバー側（Streamlit プロセス）で実行し、
  ブラウザへは ID トークンを渡さない（CORS 設定も不要）。
- パスワードはメモリ上で Cognito へ送信するのみで、保存・ログ出力しない。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

# 会話 API Lambda のタイムアウト（29 秒）と API Gateway の統合上限（30 秒）を上回る待機時間
HTTP_TIMEOUT_SECONDS = 35
# 有効期限の直前にトークンを使わないための余裕（秒）
TOKEN_EXPIRY_MARGIN_SECONDS = 60
CHALLENGE_NEW_PASSWORD = "NEW_PASSWORD_REQUIRED"


class AuthError(Exception):
    """認証失敗（利用者へ表示する日本語メッセージを保持する）。"""


class ApiError(Exception):
    """会話 API の呼び出し失敗（HTTP ステータスと日本語メッセージを保持する）。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class AuthTokens:
    """会話 API の呼び出しに使用する ID トークンと有効期限（UNIX 時刻）。"""

    id_token: str
    expires_at: float

    def is_valid(self, now: float | None = None) -> bool:
        """有効期限まで十分な余裕があるか。"""
        current = time.time() if now is None else now
        return current + TOKEN_EXPIRY_MARGIN_SECONDS < self.expires_at


@dataclass(frozen=True)
class NewPasswordChallenge:
    """管理者作成直後の利用者に求められる初回パスワード変更のチャレンジ。"""

    username: str
    session: str


def _tokens_from_result(result: dict[str, Any], now: float) -> AuthTokens:
    id_token = str(result.get("IdToken", ""))
    if not id_token:
        raise AuthError("認証結果に ID トークンが含まれていません。")
    return AuthTokens(id_token=id_token, expires_at=now + int(result.get("ExpiresIn", 0)))


def _auth_error_message(exc: ClientError) -> str:
    code = str(exc.response.get("Error", {}).get("Code", ""))
    if code in {"NotAuthorizedException", "UserNotFoundException"}:
        # 利用者の存在有無を推測されないよう、両者を同一のメッセージとする
        return "メールアドレスまたはパスワードが正しくありません。"
    if code == "InvalidPasswordException":
        return "新しいパスワードがパスワードポリシーを満たしていません。"
    if code == "PasswordResetRequiredException":
        return "パスワードの再設定が必要です。システム管理者へお問い合わせください。"
    if code in {"TooManyRequestsException", "LimitExceededException"}:
        return "試行回数が上限に達しました。時間をおいて再度お試しください。"
    return "認証に失敗しました。システム管理者へお問い合わせください。"


def sign_in(
    cognito_client: Any, client_id: str, username: str, password: str
) -> AuthTokens | NewPasswordChallenge:
    """USER_PASSWORD_AUTH でサインインし、トークンまたは初回パスワード変更チャレンジを返す。"""
    now = time.time()
    try:
        response = cognito_client.initiate_auth(
            AuthFlow="USER_PASSWORD_AUTH",
            ClientId=client_id,
            AuthParameters={"USERNAME": username, "PASSWORD": password},
        )
    except ClientError as exc:
        raise AuthError(_auth_error_message(exc)) from exc
    except BotoCoreError as exc:
        raise AuthError("認証サービスへ接続できません。ネットワーク設定をご確認ください。") from exc

    if response.get("ChallengeName") == CHALLENGE_NEW_PASSWORD:
        return NewPasswordChallenge(username=username, session=str(response.get("Session", "")))
    if response.get("ChallengeName"):
        raise AuthError("未対応の認証方式が要求されました。システム管理者へお問い合わせください。")
    return _tokens_from_result(response.get("AuthenticationResult", {}), now)


def complete_new_password(
    cognito_client: Any, client_id: str, challenge: NewPasswordChallenge, new_password: str
) -> AuthTokens:
    """初回パスワード変更チャレンジに応答し、トークンを取得する。"""
    now = time.time()
    try:
        response = cognito_client.respond_to_auth_challenge(
            ClientId=client_id,
            ChallengeName=CHALLENGE_NEW_PASSWORD,
            Session=challenge.session,
            ChallengeResponses={"USERNAME": challenge.username, "NEW_PASSWORD": new_password},
        )
    except ClientError as exc:
        raise AuthError(_auth_error_message(exc)) from exc
    except BotoCoreError as exc:
        raise AuthError("認証サービスへ接続できません。ネットワーク設定をご確認ください。") from exc
    return _tokens_from_result(response.get("AuthenticationResult", {}), now)


class ChatApiClient:
    """会話 API（POST /chat・GET /sessions/{id}/messages）の HTTP クライアント。"""

    def __init__(self, base_url: str, opener: Any = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._open = opener or urllib.request.urlopen

    def post_chat(self, tokens: AuthTokens, session_id: str, message: str) -> dict[str, Any]:
        """相談内容を送信し、応答（reply・blocked・masked・session_id）を返す。"""
        body = json.dumps({"session_id": session_id, "message": message}, ensure_ascii=False)
        return self._request("POST", "/chat", tokens, body.encode("utf-8"))

    def list_messages(
        self, tokens: AuthTokens, session_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        """本人のセッションに属する会話履歴を時系列で返す。"""
        path = (
            f"/sessions/{urllib.parse.quote(session_id, safe='')}/messages"
            f"?{urllib.parse.urlencode({'limit': limit})}"
        )
        payload = self._request("GET", path, tokens)
        messages = payload.get("messages", [])
        return messages if isinstance(messages, list) else []

    def _request(
        self, method: str, path: str, tokens: AuthTokens, data: bytes | None = None
    ) -> dict[str, Any]:
        if not tokens.is_valid():
            raise ApiError(401, "ログインの有効期限が切れました。再度ログインしてください。")
        request = urllib.request.Request(
            self._base_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {tokens.id_token}",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        try:
            with self._open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                return _decode_json(response.read())
        except urllib.error.HTTPError as exc:
            raise ApiError(exc.code, _http_error_message(exc)) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ApiError(
                0, "会話 API へ接続できません。URL とネットワーク設定をご確認ください。"
            ) from exc


def _decode_json(raw: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiError(0, "会話 API の応答形式が不正です。") from exc
    return payload if isinstance(payload, dict) else {}


def _http_error_message(exc: urllib.error.HTTPError) -> str:
    """会話 API（Lambda）の日本語エラーメッセージを優先し、無い場合はステータスに応じた文言を返す。

    API Gateway 自身が返す英語の message（例: Service Unavailable）は利用者へ表示しない。
    """
    try:
        payload = _decode_json(exc.read())
    except ApiError:
        payload = {}
    message = payload.get("error")
    if isinstance(message, str) and message:
        return message
    if exc.code == 401:
        return "認証に失敗しました。再度ログインしてください。"
    if exc.code == 429:
        return "リクエストが集中しています。時間をおいて再度お試しください。"
    if exc.code in {503, 504}:
        return (
            "生成 AI サービスに一時的に接続できません。"
            "デモ用の VPC エンドポイントが無効になっている可能性があります。"
        )
    return f"会話 API の呼び出しに失敗しました（HTTP {exc.code}）。"
