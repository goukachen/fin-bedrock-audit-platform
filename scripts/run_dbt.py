"""ローカルデータレイクの構築と dbt コマンドの実行をまとめて行うラッパースクリプト。

dbt は設定ファイル（dbt_project.yml・schema.yml 等）を OS 既定の文字コードで読み込むため、
既定が UTF-8 でない Windows 環境（cp932 / cp936 等）では日本語の説明文で
UnicodeDecodeError となる。本スクリプトは子プロセスに `PYTHONUTF8=1` を設定し、
OS を問わず同一コマンドで実行できるようにする。

実行例:
  uv run --group dbt python scripts/run_dbt.py            # 既定: dbt build
  uv run --group dbt python scripts/run_dbt.py test       # 任意の dbt サブコマンド
  uv run --group dbt python scripts/run_dbt.py --skip-lake parse
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DBT_PROJECT_DIR = REPO_ROOT / "dbt_project"
DBT_ENTRYPOINT = "from dbt.cli.main import cli; cli()"


def build_child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """子プロセス用の環境変数を構築する（UTF-8 モードを強制する）。"""
    env = dict(os.environ if base is None else base)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def build_commands(dbt_args: list[str], skip_lake: bool) -> list[tuple[list[str], Path]]:
    """実行するコマンドと作業ディレクトリの組を順に返す。"""
    commands: list[tuple[list[str], Path]] = []
    if not skip_lake:
        commands.append(
            ([sys.executable, str(REPO_ROOT / "scripts" / "build_local_lake.py")], REPO_ROOT)
        )
    # `python -m dbt.cli.main` はモジュール二重読込の RuntimeWarning を出すため、
    # エントリーポイント関数を直接呼び出す
    dbt_command = [sys.executable, "-c", DBT_ENTRYPOINT, *(dbt_args or ["build"])]
    if "--profiles-dir" not in dbt_command:
        dbt_command.extend(["--profiles-dir", "."])
    commands.append((dbt_command, DBT_PROJECT_DIR))
    return commands


def parse_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, list[str]]:
    """本スクリプトの引数と、dbt へそのまま渡す引数を分離して返す。"""
    parser = argparse.ArgumentParser(
        description="ローカルデータレイクを構築したうえで dbt コマンドを実行します。"
    )
    parser.add_argument(
        "--skip-lake",
        action="store_true",
        help="データレイクの再構築（scripts/build_local_lake.py）を省略する",
    )
    return parser.parse_known_args(argv)


def main(argv: list[str] | None = None) -> int:
    """コマンドを順に実行し、最初に失敗したコマンドの終了コードを返す。"""
    args, dbt_args = parse_args(argv)
    env = build_child_env()
    for command, cwd in build_commands(dbt_args, args.skip_lake):
        completed = subprocess.run(command, cwd=cwd, env=env, check=False)
        if completed.returncode != 0:
            return completed.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
