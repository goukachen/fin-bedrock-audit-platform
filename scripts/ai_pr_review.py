"""OpenAI 互換 LLM API を用いた Pull Request 自動レビュー投稿スクリプト。

Alibaba Cloud DashScope（Qwen）、Google Gemini、Groq、OpenRouter 等の
OpenAI 互換 Chat Completions エンドポイントへ PR 差分を送信し、
金融コンプライアンス・FinOps 観点の日本語レビューレポートを
PR コメントとして投稿・更新する。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

GITHUB_API_BASE = "https://api.github.com"
DEFAULT_LLM_API_URL = (
    "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
)
DEFAULT_LLM_MODEL = "qwen4-max"
# 推論（思考）モデルは推論過程も出力トークン上限を消費するため、十分な余裕を確保する
DEFAULT_LLM_MAX_TOKENS = 8192
DEFAULT_LLM_TIMEOUT_SECONDS = 300
# リポジトリ変数の誤設定による想定外の課金・長時間実行を防ぐための上限値
MAX_LLM_MAX_TOKENS = 16384
MAX_LLM_TIMEOUT_SECONDS = 600
COMMENT_MARKER = "<!-- ai-pr-review-marker -->"
MAX_DIFF_CHARS = 24000
IGNORED_FILENAMES = frozenset({"uv.lock", "package-lock.json", "poetry.lock"})
IGNORED_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".parquet", ".zip"}
)

SYSTEM_PROMPT = """\
あなたは日本の金融機関向けクラウド基盤（fin-bedrock-audit-platform）の
シニアアーキテクト兼セキュリティ監査員です。
提供された Pull Request の変更差分を監査し、自然で専門的な日本語で
Markdown 形式のレビューレポートを作成してください。

以下の5観点を必ず確認すること：
1. セキュリティ：認証情報・12桁 AWS Account ID のハードコード有無、
   IAM 最小権限（不要な `*` 禁止）、S3 パブリックアクセス遮断。
2. FinOps コスト最適化：常時課金リソース（RDS / NAT Gateway / カスタム KMS CMK）
   の混入有無、DynamoDB PAY_PER_REQUEST・30日 TTL、CloudWatch Logs 3日保持。
3. マルチユーザー分離・ステートレス設計：Lambda グローバル状態キャッシュの禁止、
   JWT 由来 `user_id` 抽出（IDOR 対策）、DynamoDB `pk/sk` 強制分離。
4. 日本語ドキュメント・コード品質規約：外部・面接官向け成果物（README・docs・
   コメント・Docstring・変数説明・テストデータ）に中国語が混入していないか、
   型注釈・例外処理・テスト妥当性に問題がないか。
5. 総合判定と改善提案：変更の妥当性、潜在バグ、具体的な修正案。

出力フォーマット（必ず日本語）：
### 1. 総合判定
- **ステータス**：`APPROVE推奨` または `要修正`
- **サマリー**：変更内容と品質評価を2〜3行で要約

### 2. 観点別チェック結果
- セキュリティ：
- FinOps コスト最適化：
- マルチユーザー分離・ステートレス設計：
- 日本語規約・コード品質：

### 3. 指摘事項・改善提案
- 重大度（高/中/低）と対象ファイル名を明記して箇条書き。
  問題がなければ「特段の指摘事項はありません。」と記載すること。
"""


def _configure_stdio() -> None:
    """Windows 環境での文字化けを防ぐため標準出力を UTF-8 に設定する。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _http_json(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    timeout: int = 60,
) -> Any:
    """HTTP JSON リクエストを送信し、レスポンスボディをパースして返す。"""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "fin-bedrock-audit-platform-ai-reviewer",
    }
    if extra_headers:
        headers.update(extra_headers)

    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.strip():
                return {}
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                snippet = raw.strip()[:300]
                raise RuntimeError(
                    f"非 JSON レスポンスを受信しました "
                    f"(HTTP {status_code}, {method} {url}): {snippet}"
                ) from exc
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"HTTP {exc.code} エラー ({method} {url}): {body[:500]}"
        ) from exc


def fetch_pr_context(
    repo: str, pr_number: int, token: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """GitHub API から対象 PR のメタデータと変更ファイル一覧を取得する。"""
    pr_url = f"{GITHUB_API_BASE}/repos/{repo}/pulls/{pr_number}"
    pr_meta = _http_json(pr_url, token)

    files: list[dict[str, Any]] = []
    page = 1
    while True:
        files_url = (
            f"{GITHUB_API_BASE}/repos/{repo}/pulls/{pr_number}/files"
            f"?per_page=100&page={page}"
        )
        batch = _http_json(files_url, token)
        if not batch:
            break
        files.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return pr_meta, files


def build_diff_prompt(
    pr_meta: dict[str, Any],
    files: list[dict[str, Any]],
    max_chars: int = MAX_DIFF_CHARS,
) -> tuple[str, list[str]]:
    """PR 情報と差分テキストを LLM 入力向けに整形し、除外ファイル一覧も返す。"""
    title = pr_meta.get("title", "")
    body = (pr_meta.get("body") or "").strip() or "（説明なし）"
    head_ref = pr_meta.get("head", {}).get("ref", "")
    base_ref = pr_meta.get("base", {}).get("ref", "")

    header = (
        f"PR タイトル: {title}\n"
        f"ブランチ: {head_ref} -> {base_ref}\n"
        f"PR 説明:\n{body[:2000]}\n\n"
        "=== 変更ファイル一覧および差分 ===\n"
    )

    chunks: list[str] = [header]
    skipped: list[str] = []
    current_len = len(header)
    limit_reached = False

    for item in files:
        filename = str(item.get("filename", ""))
        status = str(item.get("status", "modified"))
        patch = item.get("patch")
        path_obj = Path(filename)

        if (
            path_obj.name in IGNORED_FILENAMES
            or path_obj.suffix.lower() in IGNORED_SUFFIXES
            or not patch
        ):
            skipped.append(f"{filename} ({status})")
            continue

        if limit_reached:
            skipped.append(f"{filename} (差分長上限により省略)")
            continue

        section = f"\n--- File: {filename} ({status}) ---\n{patch}\n"
        if current_len + len(section) > max_chars:
            remaining = max_chars - current_len
            if remaining > 200:
                chunks.append(section[:remaining] + "\n... [差分長上限により省略]\n")
            skipped.append(f"{filename} (上限超過により一部または全部省略)")
            limit_reached = True
            continue

        chunks.append(section)
        current_len += len(section)

    if skipped:
        chunks.append("\n=== レビュー対象外・省略ファイル ===\n")
        chunks.extend(f"- {name}\n" for name in skipped)

    return "".join(chunks), skipped


def _extract_text(content: Any) -> str:
    """message.content（文字列・None・パーツ配列のいずれか）から本文テキストを取り出す。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        # 分割されたテキストパートは連続した本文の断片であるため区切りなしで連結し、
        # 推論過程・画像等の非テキストパートは本文に含めない
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type", "text") == "text":
                parts.append(str(part.get("text", "")))
        return "".join(parts).strip()
    return str(content).strip()


def _warn(message: str) -> None:
    """設定値の補正など、処理は継続するが確認が必要な事象を標準エラーへ出力する。"""
    print(f"警告: {message}", file=sys.stderr)


def _parse_bool_env(raw: str | None, name: str = "") -> bool | None:
    """真偽値の環境変数を解釈する。未設定・空文字・解釈不能な値は None を返す。

    解釈不能な値の場合はパラメータ未送信となるため、警告を出力する。
    """
    if raw is None:
        return None
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    if normalized:
        _warn(f"{name or '真偽値設定'} の値 {raw!r} を解釈できないため未指定として扱います。")
    return None


def _parse_positive_int_env(
    raw: str | None, default: int, maximum: int | None = None, name: str = ""
) -> int:
    """正の整数の環境変数を解釈する。

    未設定時は既定値、不正値の場合は警告のうえ既定値を返す。
    maximum を超える値は誤設定による過剰課金を防ぐため上限値へ丸め、警告を出力する。
    """
    label = name or "整数設定"
    stripped = (raw or "").strip()
    if not stripped:
        return default
    try:
        value = int(stripped)
    except ValueError:
        _warn(f"{label} の値 {raw!r} は整数ではないため既定値 {default} を使用します。")
        return default
    if value <= 0:
        _warn(f"{label} の値 {value} は正の整数ではないため既定値 {default} を使用します。")
        return default
    if maximum is not None and value > maximum:
        _warn(f"{label} の値 {value} は上限 {maximum} を超えるため {maximum} に丸めます。")
        return maximum
    return value


def _build_empty_content_error(
    choice: dict[str, Any], usage: Any, max_tokens: int
) -> str:
    """応答本文が空の場合に、原因調査用の診断情報を含むエラーメッセージを組み立てる。"""
    message = choice.get("message") or {}
    finish_reason = choice.get("finish_reason")
    reasoning_text = _extract_text(message.get("reasoning_content"))
    details = [
        f"finish_reason={finish_reason!r}",
        f"max_tokens={max_tokens}",
        f"reasoning_content 文字数={len(reasoning_text)}",
    ]
    if usage:
        details.append(f"usage={json.dumps(usage, ensure_ascii=False)}")

    hint = ""
    if finish_reason == "length":
        hint = (
            "出力トークン上限に到達しました。推論（思考）モデルでは推論過程が"
            "上限を消費し本文が生成されない場合があります。"
            "LLM_MAX_TOKENS の引き上げ、または LLM_ENABLE_THINKING=false の"
            "設定（プロバイダーが対応している場合）を検討してください。"
        )
    return f"LLM API の応答本文が空です（{', '.join(details)}）。{hint}"


def request_ai_review(
    prompt: str,
    api_url: str,
    model: str,
    api_key: str,
    max_tokens: int = DEFAULT_LLM_MAX_TOKENS,
    enable_thinking: bool | None = None,
    timeout: int = DEFAULT_LLM_TIMEOUT_SECONDS,
) -> str:
    """OpenAI 互換 Chat Completions API へレビュー生成を依頼し、本文を返す。

    enable_thinking が None 以外の場合のみ、DashScope 等が解釈する
    `enable_thinking` パラメータをリクエストに付与する。
    """
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
    }
    if enable_thinking is not None:
        payload["enable_thinking"] = enable_thinking

    response = _http_json(
        api_url,
        token=api_key,
        method="POST",
        payload=payload,
        extra_headers={"Accept": "application/json"},
        timeout=timeout,
    )
    choices = response.get("choices") or []
    if not choices:
        raise RuntimeError(
            "LLM API から有効な応答（choices）を取得できませんでした。"
        )
    choice = choices[0]
    if not isinstance(choice, dict):
        raise RuntimeError(
            "LLM API の応答形式が不正です"
            f"（choices[0] の型: {type(choice).__name__}）。"
        )
    usage = response.get("usage")
    print(
        f"LLM 応答受信: finish_reason={choice.get('finish_reason')!r}, "
        f"usage={json.dumps(usage, ensure_ascii=False) if usage else 'なし'}"
    )

    content = _extract_text((choice.get("message") or {}).get("content"))
    if not content:
        raise RuntimeError(_build_empty_content_error(choice, usage, max_tokens))
    if choice.get("finish_reason") == "length":
        content += (
            "\n\n> ※ 出力トークン上限に到達したため、"
            "レポートが途中で打ち切られている可能性があります。"
        )
    return content


def upsert_pr_comment(
    repo: str, pr_number: int, body: str, token: str
) -> str:
    """マーカー付き既存コメントがあれば更新し、なければ新規投稿する。"""
    comments_url = (
        f"{GITHUB_API_BASE}/repos/{repo}/issues/{pr_number}/comments?per_page=100"
    )
    existing_comments = _http_json(comments_url, token)

    target_comment_id: int | None = None
    for comment in existing_comments:
        if COMMENT_MARKER in str(comment.get("body", "")):
            target_comment_id = int(comment["id"])
            break

    if target_comment_id is not None:
        patch_url = (
            f"{GITHUB_API_BASE}/repos/{repo}/issues/comments/{target_comment_id}"
        )
        _http_json(patch_url, token=token, method="PATCH", payload={"body": body})
        return f"updated (comment_id={target_comment_id})"

    post_url = f"{GITHUB_API_BASE}/repos/{repo}/issues/{pr_number}/comments"
    created = _http_json(
        post_url, token=token, method="POST", payload={"body": body}
    )
    return f"created (comment_id={created.get('id')})"


def format_comment_body(
    review_markdown: str, model: str, file_count: int, skipped: list[str]
) -> str:
    """PR コメント表示用にヘッダーとマーカーを付与した本文を構築する。"""
    note = (
        f"> 使用モデル: `{model}` / 対象ファイル総数: `{file_count}`"
        f" / 省略・除外: `{len(skipped)}`"
    )
    return (
        f"{COMMENT_MARKER}\n"
        "## AI 品質・コンプライアンス自動レビューレポート\n\n"
        f"{note}\n\n"
        f"{review_markdown}\n"
    )


def main() -> int:
    """環境変数から PR 情報を読み込み、AI レビューを実行してコメント投稿する。"""
    _configure_stdio()

    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    pr_raw = os.environ.get("PR_NUMBER", "").strip()
    llm_api_key = os.environ.get("LLM_API_KEY", "").strip()
    llm_api_url = (
        os.environ.get("LLM_API_URL", DEFAULT_LLM_API_URL).strip()
        or DEFAULT_LLM_API_URL
    )
    llm_model = (
        os.environ.get("LLM_MODEL", DEFAULT_LLM_MODEL).strip()
        or DEFAULT_LLM_MODEL
    )

    if not github_token or not repo or not pr_raw:
        print(
            "エラー: GITHUB_TOKEN / GITHUB_REPOSITORY / PR_NUMBER は必須です。",
            file=sys.stderr,
        )
        return 2

    if not llm_api_key:
        print(
            "エラー: リポジトリ Secrets に LLM_API_KEY が未設定のため "
            "AI レビューを実行できません。",
            file=sys.stderr,
        )
        return 2

    try:
        pr_number = int(pr_raw)
    except ValueError:
        print(
            f"エラー: PR_NUMBER が整数ではありません（入力値: {pr_raw}）",
            file=sys.stderr,
        )
        return 2

    pr_meta, files = fetch_pr_context(repo, pr_number, github_token)
    if not files:
        print("変更ファイルが存在しないため AI レビューをスキップします。")
        return 0

    prompt, skipped = build_diff_prompt(pr_meta, files)
    review_text = request_ai_review(
        prompt=prompt,
        api_url=llm_api_url,
        model=llm_model,
        api_key=llm_api_key,
        max_tokens=_parse_positive_int_env(
            os.environ.get("LLM_MAX_TOKENS"),
            DEFAULT_LLM_MAX_TOKENS,
            maximum=MAX_LLM_MAX_TOKENS,
            name="LLM_MAX_TOKENS",
        ),
        enable_thinking=_parse_bool_env(
            os.environ.get("LLM_ENABLE_THINKING"), name="LLM_ENABLE_THINKING"
        ),
        timeout=_parse_positive_int_env(
            os.environ.get("LLM_TIMEOUT_SECONDS"),
            DEFAULT_LLM_TIMEOUT_SECONDS,
            maximum=MAX_LLM_TIMEOUT_SECONDS,
            name="LLM_TIMEOUT_SECONDS",
        ),
    )
    comment_body = format_comment_body(
        review_markdown=review_text,
        model=llm_model,
        file_count=len(files),
        skipped=skipped,
    )
    result = upsert_pr_comment(repo, pr_number, comment_body, github_token)
    print(f"AI レビューコメント投稿完了: PR #{pr_number} ({result})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
