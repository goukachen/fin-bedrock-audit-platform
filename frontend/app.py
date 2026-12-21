"""監査相談アシスタント（Streamlit ローカルフロントエンド）。

起動例（リポジトリ直下）:
  uv run --group frontend streamlit run frontend/app.py

- Cognito へのサインイン・会話 API の呼び出しはすべて Streamlit のサーバー側で実行する。
- ID トークンはセッション状態（st.session_state）にのみ保持し、ファイル・ログへ出力しない。
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any

import boto3
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from frontend.audit_client import (  # noqa: E402
    ApiError,
    AuthError,
    AuthTokens,
    ChatApiClient,
    NewPasswordChallenge,
    complete_new_password,
    sign_in,
)
from frontend.settings import FrontendSettings, SettingsError, load_settings  # noqa: E402

SUGGESTIONS = {
    ":material/summarize: 日次集計": "2026-12-08 の日次コンプライアンス集計を教えてください。",
    ":material/flag: 要確認取引": "2026-12-08 の高額取引を件数の多い順に 5 件教えてください。",
    ":material/block: 隔離理由": "2026-12-08 に隔離された取引の理由別件数を教えてください。",
    ":material/leaderboard: 口座リスクスコア": (
        "2026-12-07 のリスクスコアが高い口座を上位 5 件、点数の内訳とあわせて教えてください。"
    ),
    ":material/trending_up: 要確認件数の予測": (
        "2026-12-07 までの要確認取引件数の推移と、翌取込日の予測値を教えてください。"
    ),
}

st.set_page_config(page_title="監査相談アシスタント", page_icon=":material/fact_check:")


@st.cache_resource
def get_settings() -> FrontendSettings:
    """接続設定（Terraform 出力の読み込みを伴うため 1 回のみ取得する）。"""
    return load_settings()


@st.cache_resource
def get_cognito_client(region: str) -> Any:
    """Cognito ユーザープール用クライアント（認証情報を保持しないため共有可能）。"""
    return boto3.client("cognito-idp", region_name=region)


def init_state() -> None:
    """セッション状態を初期化する（利用者ごとのブラウザセッション単位で保持）。"""
    st.session_state.setdefault("tokens", None)
    st.session_state.setdefault("challenge", None)
    st.session_state.setdefault("username", "")
    st.session_state.setdefault("session_id", str(uuid.uuid4()))
    st.session_state.setdefault("messages", [])
    st.session_state.setdefault("notice", "")


def new_conversation() -> None:
    st.session_state.session_id = str(uuid.uuid4())
    st.session_state.messages = []


def sign_out() -> None:
    st.session_state.tokens = None
    st.session_state.challenge = None
    st.session_state.username = ""
    new_conversation()


def queue_suggestion(key: str) -> None:
    """選択された質問例を一度限りの送信予定に移し、選択状態を解除する。"""
    selected = st.session_state.get(key)
    if selected in SUGGESTIONS:
        st.session_state.pending_prompt = SUGGESTIONS[selected]
    st.session_state[key] = None


def to_message(role: str, content: str, **extra: Any) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex, "role": role, "content": content, **extra}


def render_sign_in(settings: FrontendSettings) -> None:
    """サインインフォーム（初回ログイン時は新しいパスワードの設定フォーム）。"""
    cognito = get_cognito_client(settings.region)
    challenge: NewPasswordChallenge | None = st.session_state.challenge

    if challenge is None:
        with st.form("sign_in"):
            st.subheader("サインイン")
            username = st.text_input("メールアドレス", type="email", autocomplete="username")
            password = st.text_input("パスワード", type="password", autocomplete="current-password")
            submitted = st.form_submit_button("サインイン", icon=":material/login:", type="primary")
        if submitted:
            if not username or not password:
                st.error("メールアドレスとパスワードを入力してください。")
                return
            try:
                result = sign_in(cognito, settings.cognito_client_id, username, password)
            except AuthError as exc:
                st.error(str(exc))
                return
            st.session_state.username = username
            if isinstance(result, NewPasswordChallenge):
                st.session_state.challenge = result
            else:
                st.session_state.tokens = result
            st.rerun()
        return

    st.info(
        "管理者が発行した仮パスワードでのサインインです。新しいパスワードを設定してください。",
        title="初回サインイン",
    )
    with st.form("new_password"):
        new_password = st.text_input(
            "新しいパスワード", type="password", autocomplete="new-password"
        )
        confirm = st.text_input(
            "新しいパスワード（確認）", type="password", autocomplete="new-password"
        )
        submitted = st.form_submit_button("パスワードを設定", type="primary")
    if submitted:
        if not new_password or new_password != confirm:
            st.error("新しいパスワードが一致しません。")
            return
        try:
            tokens = complete_new_password(
                cognito, settings.cognito_client_id, challenge, new_password
            )
        except AuthError as exc:
            st.error(str(exc))
            return
        st.session_state.challenge = None
        st.session_state.tokens = tokens
        st.rerun()
    st.button("サインインをやり直す", type="tertiary", on_click=sign_out)


def render_sidebar(api: ChatApiClient, tokens: AuthTokens) -> None:
    """利用者情報・会話の切替・過去セッションの履歴読込。"""
    with st.sidebar:
        st.caption("サインイン中の利用者")
        st.markdown(st.session_state.username)
        st.button(
            "新しい会話",
            icon=":material/edit_square:",
            width="stretch",
            on_click=new_conversation,
        )
        st.caption("現在のセッション ID")
        st.code(st.session_state.session_id, language=None)

        with st.form("load_history"):
            session_id = st.text_input("セッション ID", placeholder="過去の会話のセッション ID")
            load = st.form_submit_button(
                "会話履歴を表示", icon=":material/history:", width="stretch"
            )
        if load and session_id.strip():
            try:
                history = api.list_messages(tokens, session_id.strip())
            except ApiError as exc:
                handle_api_error(exc)
            else:
                st.session_state.session_id = session_id.strip()
                st.session_state.messages = [
                    to_message(str(m.get("role", "")), str(m.get("content", ""))) for m in history
                ]
                st.rerun()

        st.button("サインアウト", icon=":material/logout:", width="stretch", on_click=sign_out)


def handle_api_error(exc: ApiError) -> None:
    """認証切れはサインアウトし、その他は日本語メッセージを表示する。"""
    if exc.status == 401:
        sign_out()
        st.session_state.notice = exc.message
        st.rerun()
    st.error(exc.message)


def render_message(message: dict[str, Any]) -> None:
    with st.chat_message(message["role"]):
        if message.get("blocked"):
            st.warning(message["content"], title="コンプライアンス上の理由で処理を中止しました")
        else:
            st.markdown(message["content"])
        if message.get("masked"):
            st.caption(":material/shield: 個人情報の可能性がある箇所をマスキングしました。")


def render_chat(api: ChatApiClient, tokens: AuthTokens) -> None:
    st.title("監査相談アシスタント")
    st.caption(
        "取引データの監査観点に加え、日次集計・要確認取引・隔離理由・口座リスクスコア・"
        "要確認件数の予測を集計済みデータから回答します。"
        "口座 ID は一部伏字、備考欄は参照しません。"
    )

    prompt = st.chat_input("監査に関する質問を入力", submit_mode="disable")
    # 質問例の選択は 1 回だけ送信する（送信失敗後の再実行で同じ質問を自動再送しない）
    pending = st.session_state.pop("pending_prompt", None)
    prompt = prompt or pending
    messages: list[dict[str, Any]] = st.session_state.messages

    if not messages and not prompt:
        key = f"suggestions_{st.session_state.session_id}"
        st.pills(
            "質問の例",
            list(SUGGESTIONS),
            label_visibility="collapsed",
            key=key,
            on_change=queue_suggestion,
            args=(key,),
        )

    for message in messages:
        render_message(message)

    if not prompt:
        return

    user_message = to_message("user", prompt)
    messages.append(user_message)
    render_message(user_message)
    with st.chat_message("assistant"):
        with st.spinner("監査データを照会しながら回答を作成しています..."):
            try:
                result = api.post_chat(tokens, st.session_state.session_id, prompt)
            except ApiError as exc:
                messages.pop()
                handle_api_error(exc)
                return
    messages.append(
        to_message(
            "assistant",
            str(result.get("reply", "")),
            blocked=bool(result.get("blocked")),
            masked=bool(result.get("masked")),
        )
    )
    st.rerun()


init_state()
try:
    app_settings = get_settings()
except SettingsError as exc:
    st.error(str(exc), title="接続設定エラー")
    st.stop()

current_tokens: AuthTokens | None = st.session_state.tokens
if current_tokens is not None and not current_tokens.is_valid():
    sign_out()
    st.session_state.notice = "ログインの有効期限が切れました。再度サインインしてください。"
    current_tokens = None
if current_tokens is None:
    st.title("監査相談アシスタント")
    if st.session_state.notice:
        st.warning(st.session_state.notice)
        st.session_state.notice = ""
    render_sign_in(app_settings)
else:
    chat_api = ChatApiClient(app_settings.api_url)
    render_sidebar(chat_api, current_tokens)
    render_chat(chat_api, current_tokens)
