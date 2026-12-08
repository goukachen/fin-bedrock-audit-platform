"""lambda_validator の完全オフライン単体テスト（moto / pytest 使用）。

すべての AWS S3 呼び出しは moto（@mock_aws）によりローカルモック化され、
クラウド課金ゼロで形式検証・冪等性・quarantine 隔離・Parquet 変換を検証する。
"""

from __future__ import annotations

import csv
import io
import random
from typing import Any

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from faker import Faker
from moto import mock_aws

from lambda_validator.handler import lambda_handler
from lambda_validator.parquet_writer import (
    TRANSACTIONS_ARROW_SCHEMA,
    serialize_transactions_to_parquet,
)
from lambda_validator.validator import REQUIRED_COLUMNS, parse_transactions_csv


@pytest.fixture
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """テスト用のダミー AWS 認証情報およびバケット環境変数を設定する。"""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SECURITY_TOKEN", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")
    monkeypatch.setenv("PROCESSED_BUCKET", "test-fin-processed-bucket")
    monkeypatch.setenv("QUARANTINE_BUCKET", "test-fin-quarantine-bucket")


def _build_csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    """取引辞書のリストから UTF-8 CSV バイト列を生成する。"""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=REQUIRED_COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _build_s3_event(bucket: str, key: str) -> dict[str, Any]:
    """標準的な S3 PutObject イベント通知ペイロードを構築する。"""
    return {
        "Records": [
            {
                "eventSource": "aws:s3",
                "s3": {
                    "bucket": {"name": bucket},
                    "object": {"key": key},
                },
            }
        ]
    }


def test_parse_valid_and_pii_transactions() -> None:
    """正常 JPY 取引および PII 備考付き正常形式レコードが検証を通過することを確認する。"""
    rows = [
        {
            "tx_id": "TX-20261208-00001",
            "tx_date": "2026-12-08T09:30:00+09:00",
            "account_id": "ACC-101-1234567",
            "amount": "25000",
            "currency": "JPY",
            "merchant_name": "株式会社テスト商事",
            "memo": "通常決済（法人カード利用）",
        },
        {
            "tx_id": "TX-20261208-00002",
            "tx_date": "2026-12-08T10:15:00+09:00",
            "account_id": "ACC-202-7654321",
            "amount": "120000",
            "currency": "JPY",
            "merchant_name": "合同会社サンプル電気",
            "memo": "顧客 山田 太郎 様（携帯: 090-1111-2222）より照会あり",
        },
    ]

    result = parse_transactions_csv(_build_csv_bytes(rows))

    assert len(result.valid_records) == 2
    assert len(result.quarantined_records) == 0
    assert result.valid_records[0]["amount"] == 25000
    assert isinstance(result.valid_records[0]["amount"], int)
    assert result.valid_records[1]["tx_id"] == "TX-20261208-00002"


def test_parse_quarantines_anomalies_and_duplicates() -> None:
    """重複 tx_id・金額不正・日時不正・通貨不正・文字コード異常・欠損が隔離されることを確認する。"""
    rows = [
        {
            "tx_id": "TX-20261208-00001",
            "tx_date": "2026-12-08T09:00:00+09:00",
            "account_id": "ACC-100-1111111",
            "amount": "10000",
            "currency": "JPY",
            "merchant_name": "正常加盟店株式会社",
            "memo": "通常決済",
        },
        {
            "tx_id": "TX-20261208-00001",
            "tx_date": "2026-12-08T09:05:00+09:00",
            "account_id": "ACC-100-1111111",
            "amount": "10000",
            "currency": "JPY",
            "merchant_name": "重複加盟店株式会社",
            "memo": "再送データ",
        },
        {
            "tx_id": "TX-20261208-00002",
            "tx_date": "2026-12-08T09:10:00+09:00",
            "account_id": "ACC-100-2222222",
            "amount": "金額不明",
            "currency": "JPY",
            "merchant_name": "金額異常商店",
            "memo": "非数値",
        },
        {
            "tx_id": "TX-20261208-00003",
            "tx_date": "2026/99/99 25:61:00",
            "account_id": "ACC-100-3333333",
            "amount": "-500",
            "currency": "JPY",
            "merchant_name": "日時異常商店",
            "memo": "負値・不正日時",
        },
        {
            "tx_id": "TX-20261208-00004",
            "tx_date": "2026-12-08T09:20:00+09:00",
            "account_id": "ACC-100-4444444",
            "amount": "5000",
            "currency": "USD",
            "merchant_name": "外貨加盟店",
            "memo": "未対応通貨",
        },
        {
            "tx_id": "TX-20261208-00005",
            "tx_date": "2026-12-08T09:25:00+09:00",
            "account_id": "ACC-100-5555555",
            "amount": "8000",
            "currency": "JPY",
            "merchant_name": "文字化け\ufffd商店",
            "memo": "置換文字混入",
        },
        {
            "tx_id": "TX-20261208-00006",
            "tx_date": "2026-12-08T09:30:00+09:00",
            "account_id": "",
            "amount": "8000",
            "currency": "JPY",
            "merchant_name": "口座欠損商店",
            "memo": "必須欠損",
        },
    ]

    result = parse_transactions_csv(_build_csv_bytes(rows))

    assert len(result.valid_records) == 1
    assert result.valid_records[0]["tx_id"] == "TX-20261208-00001"
    assert len(result.quarantined_records) == 6

    reasons = [rec["quarantine_reason"] for rec in result.quarantined_records]
    assert "重複トランザクションID" in reasons[0]
    assert "金額フォーマット不正" in reasons[1]
    assert "日時フォーマット不正" in reasons[2] and "金額フォーマット不正" in reasons[2]
    assert "未対応通貨コード" in reasons[3]
    assert "文字コード異常" in reasons[4]
    assert "必須項目が欠損" in reasons[5]


def test_parse_invalid_utf8_bytes_quarantines_only_corrupted_row() -> None:
    """不正な UTF-8 バイト列を含む行のみが文字コード異常として隔離されることを確認する。"""
    raw = (
        b"tx_id,tx_date,account_id,amount,currency,merchant_name,memo\n"
        b"TX-20261208-00010,2026-12-08T10:00:00+09:00,ACC-101-1111111,1500,JPY,OK,ok\n"
        b"TX-20261208-00011,2026-12-08T10:01:00+09:00,ACC-101-2222222,1500,JPY,BAD\xff,bad\n"
    )

    result = parse_transactions_csv(raw)

    assert len(result.valid_records) == 1
    assert result.valid_records[0]["tx_id"] == "TX-20261208-00010"
    assert len(result.quarantined_records) == 1
    assert "文字コード異常" in result.quarantined_records[0]["quarantine_reason"]


def test_parse_missing_required_header_raises() -> None:
    """必須カラムが欠落した CSV ヘッダーに対して ValueError を送出することを確認する。"""
    bad_csv = b"tx_id,amount,currency\nTX-1,1000,JPY\n"
    with pytest.raises(ValueError, match="必須カラムが不足"):
        parse_transactions_csv(bad_csv)


def test_parse_empty_csv_returns_empty_result() -> None:
    """空の CSV バイト列に対してエラーにならず空の結果を返すことを確認する。"""
    result = parse_transactions_csv(b"")
    assert result.valid_records == []
    assert result.quarantined_records == []


def test_serialize_and_read_back_parquet() -> None:
    """Parquet 変換結果が定義済み Arrow スキーマ通りに復元できることを確認する。"""
    records = [
        {
            "tx_id": "TX-20261208-00001",
            "tx_date": "2026-12-08T11:00:00+09:00",
            "account_id": "ACC-301-9999999",
            "amount": 45000,
            "currency": "JPY",
            "merchant_name": "株式会社アロー商事",
            "memo": "Parquet 変換テスト",
        }
    ]

    parquet_bytes = serialize_transactions_to_parquet(records)
    table = pq.read_table(pa.BufferReader(parquet_bytes))

    assert table.schema.equals(TRANSACTIONS_ARROW_SCHEMA)
    assert table.num_rows == 1
    assert table.to_pylist() == records


@mock_aws
def test_lambda_handler_end_to_end_and_idempotent_skip(aws_env: None) -> None:
    """moto S3 3層バケット上で検証・隔離・Parquet 変換および再実行スキップを確認する。"""
    s3 = boto3.client("s3", region_name="ap-northeast-1")
    raw_bucket = "test-fin-raw-bucket"
    processed_bucket = "test-fin-processed-bucket"
    quarantine_bucket = "test-fin-quarantine-bucket"
    region_cfg = {"LocationConstraint": "ap-northeast-1"}

    for bucket in (raw_bucket, processed_bucket, quarantine_bucket):
        s3.create_bucket(Bucket=bucket, CreateBucketConfiguration=region_cfg)

    rows = [
        {
            "tx_id": "TX-20261208-00001",
            "tx_date": "2026-12-08T12:00:00+09:00",
            "account_id": "ACC-501-1111111",
            "amount": "30000",
            "currency": "JPY",
            "merchant_name": "株式会社第一決済",
            "memo": "正常取引",
        },
        {
            "tx_id": "TX-20261208-00001",
            "tx_date": "2026-12-08T12:05:00+09:00",
            "account_id": "ACC-501-1111111",
            "amount": "30000",
            "currency": "JPY",
            "merchant_name": "株式会社第一決済",
            "memo": "重複再送",
        },
        {
            "tx_id": "TX-20261208-00002",
            "tx_date": "2026-12-08T12:10:00+09:00",
            "account_id": "ACC-501-2222222",
            "amount": "INVALID",
            "currency": "JPY",
            "merchant_name": "異常商事",
            "memo": "形式エラー",
        },
    ]
    source_key = "incoming/daily_transactions_20261208.csv"
    s3.put_object(Bucket=raw_bucket, Key=source_key, Body=_build_csv_bytes(rows))

    event = _build_s3_event(raw_bucket, source_key)
    response = lambda_handler(event, None)

    assert response["statusCode"] == 200
    assert response["processed_files"] == 1
    item = response["results"][0]
    assert item["status"] == "processed"
    assert item["valid_count"] == 1
    assert item["quarantined_count"] == 2
    assert item["processed_key"] == (
        "transactions/dt=2026-12-08/daily_transactions_20261208.parquet"
    )
    assert item["quarantine_key"] == (
        "quarantine/dt=2026-12-08/daily_transactions_20261208_quarantine.csv"
    )

    # processed バケットの Parquet 内容を復元して検証
    parquet_obj = s3.get_object(Bucket=processed_bucket, Key=item["processed_key"])
    table = pq.read_table(pa.BufferReader(parquet_obj["Body"].read()))
    assert table.num_rows == 1
    assert table.to_pylist()[0]["tx_id"] == "TX-20261208-00001"
    assert table.to_pylist()[0]["amount"] == 30000

    # quarantine バケットの CSV 内容と隔離理由を検証
    quarantine_obj = s3.get_object(Bucket=quarantine_bucket, Key=item["quarantine_key"])
    q_rows = list(csv.DictReader(io.StringIO(quarantine_obj["Body"].read().decode("utf-8"))))
    assert len(q_rows) == 2
    assert "重複トランザクションID" in q_rows[0]["quarantine_reason"]
    assert "金額フォーマット不正" in q_rows[1]["quarantine_reason"]

    # 同一 S3 イベントの再送時にオブジェクト単位で冪等スキップされることを検証
    second_response = lambda_handler(event, None)
    assert second_response["statusCode"] == 200
    assert second_response["results"][0]["status"] == "skipped"


@mock_aws
def test_lambda_handler_with_mock_generator_ratio(aws_env: None) -> None:
    """模擬データ構成（正常80%・異常10%・PII10%）の100件バッチが90件正常・10件隔離となることを確認する。"""
    from scripts.generate_mock_data import generate_transactions

    Faker.seed(42)
    transactions = generate_transactions(
        date_str="20261208",
        total_count=100,
        fake=Faker("ja_JP"),
        rng=random.Random(42),
    )

    s3 = boto3.client("s3", region_name="ap-northeast-1")
    raw_bucket = "test-fin-raw-bucket"
    processed_bucket = "test-fin-processed-bucket"
    quarantine_bucket = "test-fin-quarantine-bucket"
    region_cfg = {"LocationConstraint": "ap-northeast-1"}

    for bucket in (raw_bucket, processed_bucket, quarantine_bucket):
        s3.create_bucket(Bucket=bucket, CreateBucketConfiguration=region_cfg)

    source_key = "daily_transactions_20261208.csv"
    s3.put_object(Bucket=raw_bucket, Key=source_key, Body=_build_csv_bytes(transactions))

    response = lambda_handler(_build_s3_event(raw_bucket, source_key), None)
    item = response["results"][0]

    assert item["status"] == "processed"
    assert item["valid_count"] == 90
    assert item["quarantined_count"] == 10


def test_lambda_handler_missing_env_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """必須環境変数が未設定の場合に RuntimeError を送出することを確認する。"""
    monkeypatch.delenv("PROCESSED_BUCKET", raising=False)
    monkeypatch.delenv("QUARANTINE_BUCKET", raising=False)

    with pytest.raises(RuntimeError, match="PROCESSED_BUCKET"):
        lambda_handler(_build_s3_event("raw", "a.csv"), None)


def test_lambda_handler_invalid_event_raises(aws_env: None) -> None:
    """不正な S3 イベント構造に対して ValueError を送出することを確認する。"""
    with pytest.raises(ValueError, match="Records"):
        lambda_handler({}, None)
