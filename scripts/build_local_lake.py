"""模擬取引 CSV からローカル検証用のデータレイク（Parquet・隔離 CSV）を構築するスクリプト。

Phase 2 の検証 Lambda と同一の検証ロジック・出力キー規則を用いて、
S3 の processed / quarantine バケットと同じディレクトリ構成をローカルに再現する。
dbt（DuckDB アダプター）はこの出力を参照するため、AWS に接続せず
staging → marts の変換とデータテストを実行できる。

出力構成（既定値: data/lake）:
  transactions/dt=YYYY-MM-DD/<元ファイル名>.parquet
  quarantine/dt=YYYY-MM-DD/<元ファイル名>_quarantine.csv
  chat_events/・cloudtrail/（模擬監査ログ。scripts/generate_mock_audit_logs.py を参照）
"""

from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

# スクリプト単体実行時にも検証 Lambda のモジュール（src/ 配下）を参照できるようにする
_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

# scripts/ をパッケージとして参照する単体テストと、スクリプト単体実行の双方に対応する
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from lambda_validator.keys import build_output_keys  # noqa: E402
from lambda_validator.parquet_writer import (  # noqa: E402
    serialize_quarantine_to_csv,
    serialize_transactions_to_parquet,
)
from lambda_validator.validator import parse_transactions_csv  # noqa: E402
from scripts.generate_mock_audit_logs import build_mock_audit_logs  # noqa: E402

SOURCE_GLOB = "daily_transactions_*.csv"
# 再構築時に全削除する出力サブディレクトリ（入力が削除された古いパーティションの残存を防ぐ）
OUTPUT_SUBDIRS = ("transactions", "quarantine")


@dataclass(frozen=True)
class BuildSummary:
    """1 ファイル分の変換結果（入力件数・正常件数・隔離件数）。"""

    source_name: str
    valid_count: int
    quarantined_count: int


def build_lake(source_dir: Path, lake_dir: Path) -> list[BuildSummary]:
    """source_dir 内の取引 CSV をすべて検証し、lake_dir へ Parquet と隔離 CSV を出力する。

    実行のたびに出力サブディレクトリ（transactions / quarantine）を削除して全件再構築する
    （ローカル検証用のため、Lambda のような冪等スキップは行わない）。
    隔離レコードが 0 件の場合も、件数突合を可能にするためヘッダーのみの CSV を出力する。
    """
    source_paths = sorted(source_dir.glob(SOURCE_GLOB))
    if not source_paths:
        # 入力が見つからない場合は既存の出力を削除せずに終了する
        return []

    for subdir in OUTPUT_SUBDIRS:
        shutil.rmtree(lake_dir / subdir, ignore_errors=True)

    summaries: list[BuildSummary] = []
    for source_path in source_paths:
        result = parse_transactions_csv(source_path.read_bytes())
        processed_key, quarantine_key = build_output_keys(source_path.name)

        processed_path = lake_dir / processed_key
        quarantine_path = lake_dir / quarantine_key
        processed_path.parent.mkdir(parents=True, exist_ok=True)
        quarantine_path.parent.mkdir(parents=True, exist_ok=True)

        processed_path.write_bytes(serialize_transactions_to_parquet(result.valid_records))
        quarantine_path.write_bytes(serialize_quarantine_to_csv(result.quarantined_records))

        summaries.append(
            BuildSummary(
                source_name=source_path.name,
                valid_count=len(result.valid_records),
                quarantined_count=len(result.quarantined_records),
            )
        )
    return summaries


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """コマンドライン引数を解析する。"""
    parser = argparse.ArgumentParser(
        description="模擬取引 CSV からローカル検証用の Parquet・隔離 CSV を生成します。"
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=Path("data/mock"),
        help="入力となる取引 CSV のディレクトリ（既定値: data/mock）",
    )
    parser.add_argument(
        "--lake-dir",
        type=Path,
        default=Path("data/lake"),
        help="Parquet・隔離 CSV の出力先ディレクトリ（既定値: data/lake）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """引数で指定された入力を変換し、ファイルごとの件数を出力する。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")

    args = parse_args(argv)
    summaries = build_lake(args.source_dir, args.lake_dir)
    if not summaries:
        print(
            f"エラー: {args.source_dir} に {SOURCE_GLOB} が見つかりません。"
            "先に scripts/generate_mock_data.py を実行してください。",
            file=sys.stderr,
        )
        return 1

    for summary in summaries:
        print(
            f"{summary.source_name}: 正常 {summary.valid_count} 件 / "
            f"隔離 {summary.quarantined_count} 件"
        )

    request_count, trail_count = build_mock_audit_logs(args.lake_dir)
    print(f"模擬監査ログ: 会話 API {request_count} 要求 / CloudTrail {trail_count} レコード")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
