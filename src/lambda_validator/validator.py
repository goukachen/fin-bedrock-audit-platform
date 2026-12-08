"""金融取引 CSV の形式検証・文字コード検査・バッチ内冪等性検証モジュール。

本モジュールは完全ステートレスで動作し、モジュールレベルの可変状態を保持しない。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

REQUIRED_COLUMNS: tuple[str, ...] = (
    "tx_id",
    "tx_date",
    "account_id",
    "amount",
    "currency",
    "merchant_name",
    "memo",
)

NON_EMPTY_COLUMNS: tuple[str, ...] = (
    "tx_id",
    "tx_date",
    "account_id",
    "amount",
    "currency",
    "merchant_name",
)

ALLOWED_CURRENCIES: frozenset[str] = frozenset({"JPY"})

# UTF-8 置換文字および改行・タブを除く制御文字を文字コード異常として検知する
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")


@dataclass(frozen=True)
class ValidationResult:
    """取引 CSV 検証結果（正常レコードと隔離対象レコードの分離結果）。"""

    valid_records: list[dict[str, Any]]
    quarantined_records: list[dict[str, Any]]


def _has_encoding_anomaly(value: str) -> bool:
    """文字列に UTF-8 置換文字（文字化け）または不正制御文字が含まれるか判定する。"""
    return "\ufffd" in value or bool(_CONTROL_CHAR_RE.search(value))


def _validate_row(
    raw_row: dict[str, str],
    seen_tx_ids: set[str],
) -> tuple[dict[str, Any] | None, list[str]]:
    """単一の取引行を検証し、正規化済みレコードまたは日本語エラー理由一覧を返す。"""
    reasons: list[str] = []
    cleaned: dict[str, str] = {
        col: (raw_row.get(col) or "").strip() for col in REQUIRED_COLUMNS
    }

    # 1. 文字コード異常（置換文字・制御文字混入）チェック
    if any(_has_encoding_anomaly(val) for val in cleaned.values()):
        reasons.append("文字コード異常（置換文字または制御文字を検出）")

    # 2. 必須項目欠損チェック
    missing_cols = [col for col in NON_EMPTY_COLUMNS if not cleaned[col]]
    if missing_cols:
        reasons.append(f"必須項目が欠損（{', '.join(missing_cols)}）")

    # 3. 日時フォーマット（ISO 8601）チェック
    if cleaned["tx_date"]:
        try:
            datetime.fromisoformat(cleaned["tx_date"])
        except ValueError:
            reasons.append("日時フォーマット不正（ISO 8601 形式のみ許可）")

    # 4. 金額フォーマット（正の整数）チェック
    parsed_amount: int | None = None
    if cleaned["amount"]:
        if _POSITIVE_INT_RE.match(cleaned["amount"]):
            parsed_amount = int(cleaned["amount"])
        else:
            reasons.append("金額フォーマット不正（正の整数のみ許可）")

    # 5. 通貨コードチェック
    if cleaned["currency"] and cleaned["currency"] not in ALLOWED_CURRENCIES:
        reasons.append("未対応通貨コード（JPY のみ許可）")

    # 6. バッチ内冪等性チェック（重複 tx_id の隔離）
    tx_id = cleaned["tx_id"]
    if tx_id and tx_id in seen_tx_ids:
        reasons.append("重複トランザクションIDを検出")

    if reasons:
        return None, reasons

    seen_tx_ids.add(tx_id)
    normalized: dict[str, Any] = {
        "tx_id": tx_id,
        "tx_date": cleaned["tx_date"],
        "account_id": cleaned["account_id"],
        "amount": parsed_amount,
        "currency": cleaned["currency"],
        "merchant_name": cleaned["merchant_name"],
        "memo": cleaned["memo"],
    }
    return normalized, []


def parse_transactions_csv(raw_bytes: bytes) -> ValidationResult:
    """S3 から取得した CSV バイト列を検証し、正常行と隔離対象行に振り分ける。

    不正な UTF-8 バイト列が含まれる場合でもファイル全体で失敗させず、
    置換文字（U+FFFD）としてデコードした上で該当行のみを隔離対象とする。
    """
    decoded = raw_bytes.decode("utf-8", errors="replace")
    if not decoded.strip():
        return ValidationResult(valid_records=[], quarantined_records=[])

    reader = csv.DictReader(io.StringIO(decoded))
    fieldnames = reader.fieldnames or []
    missing_headers = [col for col in REQUIRED_COLUMNS if col not in fieldnames]
    if missing_headers:
        raise ValueError(
            "CSV ヘッダーに必須カラムが不足しています: "
            + ", ".join(missing_headers)
        )

    valid_records: list[dict[str, Any]] = []
    quarantined_records: list[dict[str, Any]] = []
    seen_tx_ids: set[str] = set()

    for row in reader:
        # 余剰カラム（None キー）が存在する場合も形式不正として検知する
        extra_values = row.get(None)
        normalized, reasons = _validate_row(row, seen_tx_ids)
        if extra_values:
            reasons.append("CSV カラム数がスキーマ定義を超過")
            normalized = None

        if normalized is not None:
            valid_records.append(normalized)
        else:
            quarantined = {col: (row.get(col) or "") for col in REQUIRED_COLUMNS}
            quarantined["quarantine_reason"] = " / ".join(reasons)
            quarantined_records.append(quarantined)

    return ValidationResult(
        valid_records=valid_records,
        quarantined_records=quarantined_records,
    )
