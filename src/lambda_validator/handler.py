"""金融取引データ検証・隔離・Parquet 変換用 AWS Lambda ハンドラ。

完全ステートレス設計を徹底し、モジュールレベルのグローバル変数や
クラス属性にユーザー情報・処理状態・会話履歴を一切保持しない。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

from lambda_validator.parquet_writer import (
    serialize_quarantine_to_csv,
    serialize_transactions_to_parquet,
)
from lambda_validator.validator import parse_transactions_csv

LOGGER = logging.getLogger(__name__)
_DATE_SUFFIX_RE = re.compile(r"(\d{4})(\d{2})(\d{2})")


def _build_output_keys(source_key: str) -> tuple[str, str]:
    """入力 S3 キーから Athena パーティション準拠の出力キー（processed / quarantine）を生成する。"""
    filename = PurePosixPath(source_key).name
    stem = PurePosixPath(filename).stem
    match = _DATE_SUFFIX_RE.search(stem)
    partition = (
        f"dt={match.group(1)}-{match.group(2)}-{match.group(3)}"
        if match
        else "dt=unknown"
    )
    processed_key = f"transactions/{partition}/{stem}.parquet"
    quarantine_key = f"quarantine/{partition}/{stem}_quarantine.csv"
    return processed_key, quarantine_key


def _object_exists(s3_client: Any, bucket: str, key: str) -> bool:
    """指定された S3 オブジェクトが既に存在するかを HeadObject で確認する。"""
    try:
        s3_client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as exc:
        error_code = str(exc.response.get("Error", {}).get("Code", ""))
        if error_code in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise


def process_s3_object(
    source_bucket: str,
    source_key: str,
    processed_bucket: str,
    quarantine_bucket: str,
    s3_client: Any,
) -> dict[str, Any]:
    """単一の raw S3 CSV を検証し、processed（Parquet）および quarantine（CSV）へ出力する。"""
    processed_key, quarantine_key = _build_output_keys(source_key)

    # オブジェクト単位の冪等性チェック（S3 イベント重複配信時の再処理を抑止）
    if _object_exists(s3_client, processed_bucket, processed_key):
        LOGGER.info(
            "既に処理済みのオブジェクトのためスキップします: s3://%s/%s",
            processed_bucket,
            processed_key,
        )
        return {
            "source_bucket": source_bucket,
            "source_key": source_key,
            "status": "skipped",
            "reason": "処理済みオブジェクトのため冪等スキップ",
            "processed_key": processed_key,
            "quarantine_key": None,
            "valid_count": 0,
            "quarantined_count": 0,
        }

    obj = s3_client.get_object(Bucket=source_bucket, Key=source_key)
    raw_bytes: bytes = obj["Body"].read()
    result = parse_transactions_csv(raw_bytes)

    written_processed_key: str | None = None
    if result.valid_records:
        parquet_bytes = serialize_transactions_to_parquet(result.valid_records)
        s3_client.put_object(
            Bucket=processed_bucket,
            Key=processed_key,
            Body=parquet_bytes,
            ContentType="application/octet-stream",
        )
        written_processed_key = processed_key

    written_quarantine_key: str | None = None
    if result.quarantined_records:
        quarantine_bytes = serialize_quarantine_to_csv(result.quarantined_records)
        s3_client.put_object(
            Bucket=quarantine_bucket,
            Key=quarantine_key,
            Body=quarantine_bytes,
            ContentType="text/csv; charset=utf-8",
        )
        written_quarantine_key = quarantine_key

    LOGGER.info(
        "検証完了: key=%s, 正常=%d 件, 隔離=%d 件",
        source_key,
        len(result.valid_records),
        len(result.quarantined_records),
    )
    return {
        "source_bucket": source_bucket,
        "source_key": source_key,
        "status": "processed",
        "processed_key": written_processed_key,
        "quarantine_key": written_quarantine_key,
        "valid_count": len(result.valid_records),
        "quarantined_count": len(result.quarantined_records),
    }


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """S3 イベント通知を契機に取引 CSV の検証・隔離・Parquet 変換を実行する。"""
    del context  # ステートレス設計のため未使用引数を明示破棄

    processed_bucket = os.environ.get("PROCESSED_BUCKET", "").strip()
    quarantine_bucket = os.environ.get("QUARANTINE_BUCKET", "").strip()
    if not processed_bucket or not quarantine_bucket:
        raise RuntimeError(
            "環境変数 PROCESSED_BUCKET および QUARANTINE_BUCKET の設定が必須です。"
        )

    records = event.get("Records")
    if not isinstance(records, list) or not records:
        raise ValueError("S3 イベントに有効な Records が含まれていません。")

    # グローバルキャッシュを避け、リクエスト単位でクライアントを生成する
    s3_client = boto3.client("s3")
    results: list[dict[str, Any]] = []

    for record in records:
        s3_info = record.get("s3") or {}
        bucket_name = str(s3_info.get("bucket", {}).get("name", "")).strip()
        raw_key = str(s3_info.get("object", {}).get("key", "")).strip()
        if not bucket_name or not raw_key:
            raise ValueError("S3 イベントレコードにバケット名またはキーが不足しています。")

        decoded_key = unquote_plus(raw_key)
        item_result = process_s3_object(
            source_bucket=bucket_name,
            source_key=decoded_key,
            processed_bucket=processed_bucket,
            quarantine_bucket=quarantine_bucket,
            s3_client=s3_client,
        )
        results.append(item_result)

    return {
        "statusCode": 200,
        "processed_files": len(results),
        "results": results,
    }
