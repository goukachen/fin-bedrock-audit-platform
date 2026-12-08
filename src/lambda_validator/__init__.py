"""金融取引データ検証・隔離・Parquet 変換用 Lambda パッケージ。"""

from __future__ import annotations

from lambda_validator.handler import lambda_handler, process_s3_object
from lambda_validator.parquet_writer import (
    TRANSACTIONS_ARROW_SCHEMA,
    serialize_quarantine_to_csv,
    serialize_transactions_to_parquet,
)
from lambda_validator.validator import (
    ALLOWED_CURRENCIES,
    REQUIRED_COLUMNS,
    ValidationResult,
    parse_transactions_csv,
)

__all__ = [
    "ALLOWED_CURRENCIES",
    "REQUIRED_COLUMNS",
    "TRANSACTIONS_ARROW_SCHEMA",
    "ValidationResult",
    "lambda_handler",
    "parse_transactions_csv",
    "process_s3_object",
    "serialize_quarantine_to_csv",
    "serialize_transactions_to_parquet",
]
