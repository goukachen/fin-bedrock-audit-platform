"""監査相談 UI（frontend/）の単体テスト。

Cognito・会話 API への通信はすべて unittest.mock で置き換え、実 AWS へは接続しない。
画面の操作は Streamlit の AppTest（ヘッドレス実行）で検証する。
"""

from __future__ import annotations

import io
import json
import time
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from frontend import audit_client
from frontend.audit_client import (
    ApiError,
    AuthError,
    AuthTokens,
    ChatApiClient,
    NewPasswordChallenge,
    complete_new_password,
    sign_in,
)
from frontend.settings import (
    ENV_API_URL,
    ENV_CLIENT_ID,
    SettingsError,
    load_settings,
)

API_URL = "https://example.execute-api.ap-northeast-1.amazonaws.com"
CLIENT_ID = "test-client-id"
APP_PATH = Path(__file__).resolve().parents[2] / "frontend" / "app.py"


def _valid_tokens() -> AuthTokens:
    return AuthTokens(id_token="id-token-value", expires_at=time.time() + 3600)


# ---------------------------------------------------------------------------
# 接続設定
# ---------------------------------------------------------------------------


def test_settings_prefer_environment_variables() -> None:
    reader = MagicMock(return_value={})

    settings = load_settings({ENV_API_URL: API_URL, ENV_CLIENT_ID: CLIENT_ID}, reader)

    assert settings.api_url == API_URL
    assert settings.cognito_client_id == CLIENT_ID
    assert settings.region == "ap-northeast-1"
    reader.assert_not_called()


def test_settings_fall_back_to_terraform_outputs() -> None:
    reader = MagicMock(
        return_value={"chat_api_endpoint": API_URL, "cognito_user_pool_client_id": CLIENT_ID}
    )

    settings = load_settings({"AWS_REGION": "us-east-1"}, reader)

    assert (settings.api_url, settings.cognito_client_id, settings.region) == (
        API_URL,
        CLIENT_ID,
        "us-east-1",
    )


def test_settings_missing_raises_japanese_error() -> None:
    with pytest.raises(SettingsError, match="接続設定が見つかりません"):
        load_settings({}, lambda: {})


def test_settings_reject_non_https_url() -> None:
    with pytest.raises(SettingsError, match="https://"):
        load_settings({ENV_API_URL: "http://example.com", ENV_CLIENT_ID: CLIENT_ID}, dict)


# ---------------------------------------------------------------------------
# Cognito 認証
# ---------------------------------------------------------------------------


def test_sign_in_returns_id_token() -> None:
    cognito = MagicMock()
    cognito.initiate_auth.return_value = {
        "AuthenticationResult": {"IdToken": "id-token-value", "ExpiresIn": 3600}
    }

    tokens = sign_in(cognito, CLIENT_ID, "auditor@example.com", "dummy-password")

    assert isinstance(tokens, AuthTokens)
    assert tokens.id_token == "id-token-value"
    assert tokens.is_valid()
    kwargs = cognito.initiate_auth.call_args.kwargs
    assert kwargs["AuthFlow"] == "USER_PASSWORD_AUTH"
    assert kwargs["ClientId"] == CLIENT_ID


def test_sign_in_returns_new_password_challenge() -> None:
    cognito = MagicMock()
    cognito.initiate_auth.return_value = {
        "ChallengeName": "NEW_PASSWORD_REQUIRED",
        "Session": "challenge-session",
    }

    result = sign_in(cognito, CLIENT_ID, "auditor@example.com", "temporary")

    assert result == NewPasswordChallenge(
        username="auditor@example.com", session="challenge-session"
    )


def test_complete_new_password_returns_tokens() -> None:
    cognito = MagicMock()
    cognito.respond_to_auth_challenge.return_value = {
        "AuthenticationResult": {"IdToken": "id-token-value", "ExpiresIn": 3600}
    }
    challenge = NewPasswordChallenge(username="auditor@example.com", session="challenge-session")

    tokens = complete_new_password(cognito, CLIENT_ID, challenge, "new-dummy-password")

    assert tokens.id_token == "id-token-value"
    kwargs = cognito.respond_to_auth_challenge.call_args.kwargs
    assert kwargs["Session"] == "challenge-session"
    assert kwargs["ChallengeResponses"]["USERNAME"] == "auditor@example.com"


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("NotAuthorizedException", "メールアドレスまたはパスワードが正しくありません"),
        ("UserNotFoundException", "メールアドレスまたはパスワードが正しくありません"),
        ("TooManyRequestsException", "試行回数が上限"),
    ],
)
def test_sign_in_errors_are_japanese_and_hide_user_existence(code: str, message: str) -> None:
    cognito = MagicMock()
    cognito.initiate_auth.side_effect = ClientError(
        {"Error": {"Code": code, "Message": "x"}}, "InitiateAuth"
    )

    with pytest.raises(AuthError, match=message):
        sign_in(cognito, CLIENT_ID, "auditor@example.com", "wrong")


def test_sign_in_connection_error() -> None:
    cognito = MagicMock()
    cognito.initiate_auth.side_effect = EndpointConnectionError(endpoint_url="https://cognito")

    with pytest.raises(AuthError, match="接続できません"):
        sign_in(cognito, CLIENT_ID, "auditor@example.com", "dummy")


def test_expired_tokens_are_invalid() -> None:
    assert not AuthTokens(id_token="x", expires_at=time.time() + 30).is_valid()


# ---------------------------------------------------------------------------
# 会話 API クライアント
# ---------------------------------------------------------------------------


class _Response(io.BytesIO):
    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def _opener(payload: dict[str, Any], requests: list[Any]) -> Any:
    def _open(request: Any, timeout: float) -> _Response:
        requests.append((request, timeout))
        return _Response(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    return _open


def test_post_chat_sends_bearer_token_and_body() -> None:
    requests: list[Any] = []
    client = ChatApiClient(API_URL + "/", opener=_opener({"reply": "回答"}, requests))

    result = client.post_chat(_valid_tokens(), "session-0001", "質問です")

    request, timeout = requests[0]
    assert result == {"reply": "回答"}
    assert request.full_url == f"{API_URL}/chat"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer id-token-value"
    assert json.loads(request.data.decode("utf-8")) == {
        "session_id": "session-0001",
        "message": "質問です",
    }
    assert timeout >= 30


def test_list_messages_encodes_session_id() -> None:
    requests: list[Any] = []
    payload = {"messages": [{"role": "user", "content": "質問"}]}
    client = ChatApiClient(API_URL, opener=_opener(payload, requests))

    messages = client.list_messages(_valid_tokens(), "session/../x", limit=20)

    assert messages == payload["messages"]
    assert requests[0][0].full_url == f"{API_URL}/sessions/session%2F..%2Fx/messages?limit=20"
    assert requests[0][0].get_method() == "GET"


def test_api_error_message_is_propagated() -> None:
    def _open(request: Any, timeout: float) -> Any:
        body = io.BytesIO(json.dumps({"error": "message は必須です。"}).encode("utf-8"))
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, body)  # type: ignore[arg-type]

    with pytest.raises(ApiError) as exc_info:
        ChatApiClient(API_URL, opener=_open).post_chat(_valid_tokens(), "session-0001", "x")

    assert exc_info.value.status == 400
    assert exc_info.value.message == "message は必須です。"


@pytest.mark.parametrize(
    ("status", "gateway_message", "expected"),
    [
        (503, "Service Unavailable", "生成 AI サービスに一時的に接続できません"),
        (500, "Internal Server Error", "会話 API の呼び出しに失敗しました（HTTP 500）"),
        (429, "Too Many Requests", "リクエストが集中しています"),
    ],
)
def test_gateway_english_messages_are_not_shown(
    status: int, gateway_message: str, expected: str
) -> None:
    """API Gateway が返す英語の message は表示せず、日本語の文言に置き換えることを確認する。"""

    def _open(request: Any, timeout: float) -> Any:
        body = io.BytesIO(json.dumps({"message": gateway_message}).encode("utf-8"))
        raise urllib.error.HTTPError(request.full_url, status, "error", {}, body)  # type: ignore[arg-type]

    with pytest.raises(ApiError) as exc_info:
        ChatApiClient(API_URL, opener=_open).post_chat(_valid_tokens(), "session-0001", "x")

    assert expected in exc_info.value.message
    assert gateway_message not in exc_info.value.message


def test_gateway_unauthorized_is_translated() -> None:
    def _open(request: Any, timeout: float) -> Any:
        body = io.BytesIO(b'{"message":"Unauthorized"}')
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, body)  # type: ignore[arg-type]

    with pytest.raises(ApiError, match="再度ログイン") as exc_info:
        ChatApiClient(API_URL, opener=_open).post_chat(_valid_tokens(), "session-0001", "x")

    assert exc_info.value.status == 401


def test_connection_failure_is_reported() -> None:
    def _open(request: Any, timeout: float) -> Any:
        raise urllib.error.URLError("unreachable")

    with pytest.raises(ApiError, match="接続できません"):
        ChatApiClient(API_URL, opener=_open).post_chat(_valid_tokens(), "session-0001", "x")


def test_expired_token_is_not_sent() -> None:
    opener = MagicMock()
    expired = AuthTokens(id_token="x", expires_at=time.time() - 1)

    with pytest.raises(ApiError) as exc_info:
        ChatApiClient(API_URL, opener=opener).post_chat(expired, "session-0001", "x")

    assert exc_info.value.status == 401
    opener.assert_not_called()


# ---------------------------------------------------------------------------
# 画面操作（Streamlit AppTest）
# ---------------------------------------------------------------------------


@pytest.fixture
def app_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """接続設定と Cognito・会話 API を置き換え、呼び出し内容を記録する。

    戻り値の辞書の sign_in_result・post_chat_error・history を書き換えると、
    置き換え先の振る舞い（初回パスワード変更・API エラー・履歴）を切り替えられる。
    """
    monkeypatch.setenv(ENV_API_URL, API_URL)
    monkeypatch.setenv(ENV_CLIENT_ID, CLIENT_ID)
    monkeypatch.setenv("AWS_REGION", "ap-northeast-1")
    calls: dict[str, Any] = {
        "sign_in": [],
        "new_password": [],
        "post_chat": [],
        "list_messages": [],
        "sign_in_result": None,
        "post_chat_error": None,
        "history": [],
    }

    def _sign_in(
        cognito: Any, client_id: str, username: str, password: str
    ) -> AuthTokens | NewPasswordChallenge:
        calls["sign_in"].append((client_id, username))
        return calls["sign_in_result"] or _valid_tokens()

    def _complete(
        cognito: Any, client_id: str, challenge: NewPasswordChallenge, new_password: str
    ) -> AuthTokens:
        calls["new_password"].append((client_id, challenge.session))
        return _valid_tokens()

    class _FakeApi:
        def __init__(self, base_url: str) -> None:
            calls["base_url"] = base_url

        def post_chat(self, tokens: AuthTokens, session_id: str, message: str) -> dict[str, Any]:
            calls["post_chat"].append((tokens.id_token, session_id, message))
            if calls["post_chat_error"] is not None:
                raise calls["post_chat_error"]
            return {
                "session_id": session_id,
                "blocked": False,
                "masked": True,
                "reply": "隔離は 10 件です。",
            }

        def list_messages(self, tokens: AuthTokens, session_id: str) -> list[dict[str, Any]]:
            calls["list_messages"].append(session_id)
            return calls["history"]

    monkeypatch.setattr(audit_client, "sign_in", _sign_in)
    monkeypatch.setattr(audit_client, "complete_new_password", _complete)
    monkeypatch.setattr(audit_client, "ChatApiClient", _FakeApi)
    return calls


def _signed_in_app() -> Any:
    """サインイン済みの AppTest を返す。"""
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    at.text_input[0].input("auditor@example.com")
    at.text_input[1].input("dummy-password")
    at.button[0].click().run()
    assert not at.exception
    return at


def test_app_sign_in_and_chat_flow(app_env: dict[str, Any]) -> None:
    """サインイン後に相談を送信すると、API の応答とマスキング注記が表示されることを確認する。"""
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not at.exception
    assert len(at.chat_input) == 0  # 未サインイン時は相談入力を表示しない

    at.text_input[0].input("auditor@example.com")
    at.text_input[1].input("dummy-password")
    at.button[0].click().run()
    assert not at.exception
    assert app_env["sign_in"] == [(CLIENT_ID, "auditor@example.com")]
    assert len(at.chat_input) == 1

    at.chat_input[0].set_value("12月8日の隔離件数は？").run()
    assert not at.exception
    token, session_id, message = app_env["post_chat"][0]
    assert (token, message) == ("id-token-value", "12月8日の隔離件数は？")
    assert session_id == at.session_state["session_id"]
    assert "隔離は 10 件です。" in [m.value for m in at.markdown]
    assert any("マスキング" in c.value for c in at.caption)
    assert app_env["base_url"] == API_URL


def test_app_failed_suggestion_is_not_resent(app_env: dict[str, Any]) -> None:
    """質問例の送信に失敗しても、その後の再実行で同じ質問を自動再送しないことを確認する。"""
    at = _signed_in_app()
    app_env["post_chat_error"] = ApiError(503, "生成 AI サービスに一時的に接続できません。")

    pills = at.button_group[0]
    pills.set_value(pills.options[0]).run()
    assert not at.exception
    assert len(app_env["post_chat"]) == 1
    assert any("一時的に接続できません" in e.value for e in at.error)

    at.run()
    at.run()

    assert len(app_env["post_chat"]) == 1
    assert at.session_state["messages"] == []


def test_app_new_password_challenge_flow(app_env: dict[str, Any]) -> None:
    """初回サインイン時は新しいパスワードの設定を求め、不一致は拒否することを確認する。"""
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app_env["sign_in_result"] = NewPasswordChallenge(
        username="auditor@example.com", session="challenge-session"
    )
    at = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    at.text_input[0].input("auditor@example.com")
    at.text_input[1].input("temporary-password")
    at.button[0].click().run()
    assert not at.exception
    assert [i.title for i in at.info] == ["初回サインイン"]
    assert len(at.chat_input) == 0

    at.text_input[0].input("new-dummy-password")
    at.text_input[1].input("different-password")
    at.button[0].click().run()
    assert any("一致しません" in e.value for e in at.error)
    assert app_env["new_password"] == []

    at.text_input[0].input("new-dummy-password")
    at.text_input[1].input("new-dummy-password")
    at.button[0].click().run()
    assert not at.exception
    assert app_env["new_password"] == [(CLIENT_ID, "challenge-session")]
    assert len(at.chat_input) == 1


def test_app_loads_history_of_given_session(app_env: dict[str, Any]) -> None:
    """指定したセッション ID の会話履歴を表示し、現在のセッションを切り替えることを確認する。"""
    at = _signed_in_app()
    app_env["history"] = [
        {"role": "user", "content": "過去の質問", "created_at": "2026-12-08T00:00:00+00:00"},
        {"role": "assistant", "content": "過去の回答", "created_at": "2026-12-08T00:00:01+00:00"},
    ]

    at.sidebar.text_input[0].input("past-session-0001")
    at.sidebar.button[1].click().run()

    assert not at.exception
    assert app_env["list_messages"] == ["past-session-0001"]
    assert at.session_state["session_id"] == "past-session-0001"
    rendered = [m.value for m in at.markdown]
    assert "過去の質問" in rendered
    assert "過去の回答" in rendered


def test_app_signs_out_on_unauthorized(app_env: dict[str, Any]) -> None:
    """API が 401 を返した場合はサインアウトし、再サインインを案内することを確認する。"""
    at = _signed_in_app()
    app_env["post_chat_error"] = ApiError(401, "認証に失敗しました。再度ログインしてください。")

    at.chat_input[0].set_value("質問").run()

    assert not at.exception
    assert at.session_state["tokens"] is None
    assert len(at.chat_input) == 0
    assert any("再度ログイン" in w.value for w in at.warning)
