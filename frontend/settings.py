"""監査相談 UI の接続設定（環境変数、未設定時は Terraform の出力値から取得）。

アカウント固有の値（API の URL・Cognito アプリクライアント ID）はリポジトリに記載せず、
実行時に環境変数または `terraform -chdir=infra/envs/dev output` から読み込む。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TERRAFORM_DIR = REPO_ROOT / "infra" / "envs" / "dev"

ENV_API_URL = "FIN_AUDIT_CHAT_API_URL"
ENV_CLIENT_ID = "FIN_AUDIT_COGNITO_CLIENT_ID"
ENV_REGION = "AWS_REGION"
DEFAULT_REGION = "ap-northeast-1"

# Terraform の出力名（infra/envs/dev/outputs.tf）
OUTPUT_API_URL = "chat_api_endpoint"
OUTPUT_CLIENT_ID = "cognito_user_pool_client_id"


class SettingsError(Exception):
    """接続設定を取得できない場合のエラー（利用者へ表示する日本語メッセージを保持する）。"""


@dataclass(frozen=True)
class FrontendSettings:
    """会話 API の URL・Cognito アプリクライアント ID・リージョン。"""

    api_url: str
    cognito_client_id: str
    region: str


def read_terraform_outputs(terraform_dir: Path = TERRAFORM_DIR) -> dict[str, str]:
    """`terraform output -json` から文字列型の出力値を取得する（取得できない場合は空）。"""
    terraform = shutil.which("terraform")
    if terraform is None or not terraform_dir.exists():
        return {}
    try:
        proc = subprocess.run(
            [terraform, f"-chdir={terraform_dir}", "output", "-json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    try:
        outputs = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return {}
    return {
        name: item["value"]
        for name, item in outputs.items()
        if isinstance(item, dict) and isinstance(item.get("value"), str)
    }


def load_settings(
    env: Mapping[str, str] | None = None,
    terraform_reader: Callable[[], dict[str, str]] = read_terraform_outputs,
) -> FrontendSettings:
    """環境変数を優先し、不足分のみ Terraform の出力値で補完して接続設定を返す。"""
    environ = os.environ if env is None else env
    api_url = environ.get(ENV_API_URL, "").strip()
    client_id = environ.get(ENV_CLIENT_ID, "").strip()
    if not api_url or not client_id:
        outputs = terraform_reader()
        api_url = api_url or outputs.get(OUTPUT_API_URL, "").strip()
        client_id = client_id or outputs.get(OUTPUT_CLIENT_ID, "").strip()
    if not api_url or not client_id:
        raise SettingsError(
            f"接続設定が見つかりません。環境変数 {ENV_API_URL}・{ENV_CLIENT_ID} を設定するか、"
            "infra/envs/dev で terraform apply 済みであることを確認してください。"
        )
    if not api_url.startswith("https://"):
        raise SettingsError(f"{ENV_API_URL} には https:// で始まる URL を指定してください。")
    region = environ.get(ENV_REGION, "").strip() or DEFAULT_REGION
    return FrontendSettings(api_url=api_url, cognito_client_id=client_id, region=region)
