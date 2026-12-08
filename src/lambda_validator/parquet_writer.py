"""検証済み取引の Parquet 変換および隔離レコード CSV シリアライズモジュール。

ディスクへの一時ファイル出力を行わず、すべてメモリバッファ上で処理する。
"""

from __future__ import annotations

import csv
import io
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from lambda_validator.validator import REQUIRED_COLUMNS

TRANSACTIONS_ARROW_SCHEMA = pa.schema(
    [
        ("tx_id", pa.string()),
        ("tx_date", pa.string()),
        ("account_id", pa.string()),
        ("amount", pa.int64()),
        ("currency", pa.string()),
        ("merchant_name", pa.string()),
        ("memo", pa.string()),
    ]
)

QUARANTINE_CSV_COLUMNS: tuple[str, ...] = (*REQUIRED_COLUMNS, "quarantine_reason")


def serialize_transactions_to_parquet(records: list[dict[str, Any]]) -> bytes:
    """検証済み取引レコード一覧を Snappy 圧縮 Parquet バイト列へ変換する。"""
    columns: dict[str, list[Any]] = {
        field.name: [rec[field.name] for rec in records]
        for field in TRANSACTIONS_ARROW_SCHEMA
    }
    table = pa.Table.from_pydict(columns, schema=TRANSACTIONS_ARROW_SCHEMA)
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression="snappy")
    return sink.getvalue().to_pybytes()


def serialize_quarantine_to_csv(records: list[dict[str, Any]]) -> bytes:
    """隔離対象レコード一覧（理由付き）を UTF-8 CSV バイト列へ変換する。"""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=QUARANTINE_CSV_COLUMNS)
    writer.writeheader()
    for rec in records:
        writer.writerow({col: rec.get(col, "") for col in QUARANTINE_CSV_COLUMNS})
    return buffer.getvalue().encode("utf-8")
