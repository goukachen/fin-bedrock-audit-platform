"""監査データ照会ツール（Bedrock Converse の tool use から呼び出す固定 5 ツール）。

- モデルには SQL を生成させず、本モジュールで定義した固定のクエリのみを実行する。
- ツール引数は JSON スキーマに加えてサーバー側で厳格に検証し（日付形式・列挙値・件数上限）、
  値は Athena のパラメーター化クエリ（ExecutionParameters）で渡す。
- 照会先は dbt の marts 層（集計済みテーブル）に限定し、備考欄（memo）は一切返却しない。
  口座 ID は末尾 3 桁以外の数字を伏字にして返却する。
- 口座リスクスコア・要確認件数予測は集計値のみを返し、取引単位の明細（取引 ID・取引先名・
  取引日時）を含めない。
"""

from __future__ import annotations

import copy
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from chat_api.audit import (
    TOOL_FAILED,
    TOOL_REJECTED,
    TOOL_SUCCEEDED,
    TOOL_TIMED_OUT,
    UNKNOWN,
    ToolCallRecord,
)

LOGGER = logging.getLogger(__name__)

TOOL_DAILY_SUMMARY = "get_daily_compliance_summary"
TOOL_FLAGGED_TRANSACTIONS = "list_flagged_transactions"
TOOL_QUARANTINE_REASONS = "get_quarantine_reason_summary"
TOOL_ACCOUNT_RISK_RANKING = "get_account_risk_ranking"
TOOL_RISK_FORECAST = "get_risk_forecast"
_TOOL_NAMES = frozenset(
    {
        TOOL_DAILY_SUMMARY,
        TOOL_FLAGGED_TRANSACTIONS,
        TOOL_QUARANTINE_REASONS,
        TOOL_ACCOUNT_RISK_RANKING,
        TOOL_RISK_FORECAST,
    }
)

MAX_FLAGGED_LIMIT = 20
DEFAULT_FLAGGED_LIMIT = 10
MAX_RISK_RANKING_LIMIT = 20
DEFAULT_RISK_RANKING_LIMIT = 10
# 抽出する最低リスク区分（列挙値）と、照会条件に用いる risk_level の値の対応。
# 条件の値は本対応表の固定値からのみ埋め込み、利用者入力を SQL に埋め込まない
RISK_LEVEL_FILTERS: dict[str, tuple[str, ...]] = {
    "high": ("high",),
    "medium": ("high", "medium"),
    "low": ("high", "medium", "low"),
}
DEFAULT_MIN_LEVEL = "medium"
# 要確認件数予測で返却する直近の取込日数
FORECAST_WINDOW_DAYS = 7
# 1 回の Athena 照会に許容する最大待機時間（秒）。実際の待機時間は呼び出し側の残り時間で更に短縮する
MAX_QUERY_SECONDS = 8.0
POLL_INTERVAL_SECONDS = 0.3
# 結果取得の最大行数（要確認取引の上限件数と隔離理由の種類数を十分に上回る値。
# 超過時は truncated で明示）
MAX_RESULT_ROWS = 50

# Athena API 呼び出し 1 回の最悪所要時間（接続 1 秒 + 読取 1 秒、再試行なし）。
# 照会は期限内に最悪所要時間で完了できる場合にのみ各 API 呼び出しを開始する。
# ポーリング継続には「待機＋状態確認＋結果取得」の 2 回分を残す必要があるため、
# 最悪所要時間を大きく取りすぎると通常 1 秒前後で完了する照会まで打ち切られる点に注意
# （dev 環境の実測で、2.5 秒設定では照会開始から約 0.7 秒でポーリングが打ち切られた）
ATHENA_CLIENT_CONFIG = Config(
    connect_timeout=1,
    read_timeout=1,
    retries={"mode": "standard", "total_max_attempts": 1},
)
ATHENA_CALL_WORST_CASE_SECONDS = 2.0

_TIME_LIMIT_MESSAGE = (
    "監査データの照会が制限時間内に完了しませんでした。条件を絞って再度お試しください。"
)

_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

# リスク種別（列挙値）と marts の真偽値列の対応。
# 列名は本対応表からのみ選択し、利用者入力を SQL に埋め込まない
FLAG_COLUMNS: dict[str, str] = {
    "any": "is_flagged",
    "high_value": "is_high_value",
    "late_night": "is_late_night",
    "frequent_account": "is_frequent_account",
    "pii_suspected": "is_pii_suspected",
}

_DATE_PROPERTY = {
    "type": "string",
    "description": "照会対象の取込日付（YYYY-MM-DD 形式、例: 2026-12-08）",
}

TOOL_CONFIG: dict[str, Any] = {
    "tools": [
        {
            "toolSpec": {
                "name": TOOL_DAILY_SUMMARY,
                "description": (
                    "指定した取込日付の日次コンプライアンス集計（取込件数・正常件数・隔離件数・隔離率・"
                    "合計金額・リスク種別ごとの件数）を取得する。"
                ),
                "inputSchema": {
                    "json": {
                        "type": "object",
                        "properties": {"date": _DATE_PROPERTY},
                        "required": ["date"],
                    }
                },
            }
        },
        {
            "toolSpec": {
                "name": TOOL_FLAGGED_TRANSACTIONS,
                "description": (
                    "指定した取込日付でリスクフラグに該当した要確認取引を、該当フラグ数・金額の大きい順に"
                    "取得する。口座 ID は一部伏字で返却され、備考欄は含まれない。"
                    "flag_type は any（いずれか）・high_value（高額）・late_night（深夜帯）・"
                    "frequent_account（頻回取引口座）・pii_suspected（個人情報混入疑い）のいずれか。"
                ),
                "inputSchema": {
                    "json": {
                        "type": "object",
                        "properties": {
                            "date": _DATE_PROPERTY,
                            "flag_type": {
                                "type": "string",
                                "enum": list(FLAG_COLUMNS),
                                "description": "抽出するリスク種別",
                            },
                            "limit": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": MAX_FLAGGED_LIMIT,
                                "description": (
                                    f"取得件数（1〜{MAX_FLAGGED_LIMIT}、"
                                    f"既定 {DEFAULT_FLAGGED_LIMIT}）"
                                ),
                            },
                        },
                        "required": ["date", "flag_type"],
                    }
                },
            }
        },
        {
            "toolSpec": {
                "name": TOOL_QUARANTINE_REASONS,
                "description": (
                    "指定した取込日付に検証で隔離された取引の件数を隔離理由別に取得する。"
                    "複数理由に該当する取引は理由ごとに計上される。"
                ),
                "inputSchema": {
                    "json": {
                        "type": "object",
                        "properties": {"date": _DATE_PROPERTY},
                        "required": ["date"],
                    }
                },
            }
        },
        {
            "toolSpec": {
                "name": TOOL_ACCOUNT_RISK_RANKING,
                "description": (
                    "指定した取込日付の口座リスクスコア（0〜100 点）を高い順に取得する。"
                    "スコアは高額・深夜帯・頻回・個人情報混入疑いの該当有無と、同一口座の直前の"
                    "取込日に対する合計金額の乖離による加点の合計で、各配点の内訳を含む。"
                    "要確認口座の優先順位付けのための指標であり、不正の確定を意味しない。"
                    "口座 ID は一部伏字で返却され、取引の明細は含まれない。"
                    "min_level は high（高）・medium（中以上）・low（すべて）のいずれか。"
                ),
                "inputSchema": {
                    "json": {
                        "type": "object",
                        "properties": {
                            "date": _DATE_PROPERTY,
                            "min_level": {
                                "type": "string",
                                "enum": list(RISK_LEVEL_FILTERS),
                                "description": (
                                    f"抽出する最低リスク区分（既定 {DEFAULT_MIN_LEVEL}）"
                                ),
                            },
                            "limit": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": MAX_RISK_RANKING_LIMIT,
                                "description": (
                                    f"取得件数（1〜{MAX_RISK_RANKING_LIMIT}、"
                                    f"既定 {DEFAULT_RISK_RANKING_LIMIT}）"
                                ),
                            },
                        },
                        "required": ["date"],
                    }
                },
            }
        },
        {
            "toolSpec": {
                "name": TOOL_RISK_FORECAST,
                "description": (
                    f"指定した取込日付を最終日とする直近 {FORECAST_WINDOW_DAYS} 取込日の"
                    "要確認取引件数の実績と、直前の取込日の移動平均による予測値・偏差・異常判定、"
                    "および翌取込日の予測値を取得する。予測は単純な移動平均であり、"
                    "季節性や傾向は考慮しない。"
                ),
                "inputSchema": {
                    "json": {
                        "type": "object",
                        "properties": {"date": _DATE_PROPERTY},
                        "required": ["date"],
                    }
                },
            }
        },
    ]
}

# 固定クエリ。? は Athena の ExecutionParameters で置換される位置パラメーター
_SQL_DAILY_SUMMARY = (
    "SELECT partition_date, source_row_count, processed_count, quarantined_count, quarantine_rate, "
    "total_amount_jpy, high_value_count, late_night_count, frequent_account_count, "
    "pii_suspected_count, flagged_count "
    "FROM mart_daily_compliance_summary WHERE partition_date = CAST(? AS DATE)"
)
# 抽出条件の列名は FLAG_COLUMNS の固定値、LIMIT は検証済みの整数のみを埋め込む
# （いずれも利用者入力の文字列ではない）
_SQL_FLAGGED_TEMPLATE = (
    "SELECT tx_id, account_id, amount_jpy, merchant_name, "
    "CAST(transacted_at_jst AS VARCHAR) AS transacted_at_jst, "
    "is_high_value, is_late_night, is_frequent_account, is_pii_suspected, risk_flag_count, "
    "COUNT(*) OVER () AS matched_count "
    "FROM mart_transaction_risk_flags "
    "WHERE partition_date = CAST(? AS DATE) AND {flag_column} "
    "ORDER BY risk_flag_count DESC, amount_jpy DESC, tx_id "
    "LIMIT {limit}"
)
_SQL_QUARANTINE_REASONS = (
    "SELECT quarantine_reason, quarantined_count, quarantined_tx_share "
    "FROM mart_quarantine_reason_summary WHERE partition_date = CAST(? AS DATE) "
    "ORDER BY quarantined_count DESC, quarantine_reason"
)

# 区分条件は RISK_LEVEL_FILTERS の固定値、LIMIT は検証済みの整数のみを埋め込む
_SQL_RISK_RANKING_TEMPLATE = (
    "SELECT account_id, risk_score, risk_level, high_value_points, late_night_points, "
    "frequent_account_points, pii_suspected_points, amount_deviation_points, "
    "tx_count, total_amount_jpy, COUNT(*) OVER () AS matched_count "
    "FROM mart_account_risk_scores "
    "WHERE partition_date = CAST(? AS DATE) AND risk_level IN {levels} "
    "ORDER BY risk_score DESC, account_id "
    "LIMIT {limit}"
)
# 該当口座 0 件の場合に、未取込日と「指定区分以上の口座なし」を区別するための当日行数
_SQL_RISK_DAY_COUNT = (
    "SELECT COUNT(*) AS day_account_count FROM mart_account_risk_scores "
    "WHERE partition_date = CAST(? AS DATE)"
)
_SQL_RISK_FORECAST = (
    "SELECT partition_date, flagged_count, baseline_flagged_count, baseline_stddev, deviation, "
    "is_anomalous, next_day_forecast_flagged_count, high_risk_account_count "
    "FROM mart_daily_risk_forecast WHERE partition_date <= CAST(? AS DATE) "
    f"ORDER BY partition_date DESC LIMIT {FORECAST_WINDOW_DAYS}"
)
_RISK_POINT_COLUMNS = {
    "high_value": "high_value_points",
    "late_night": "late_night_points",
    "frequent_account": "frequent_account_points",
    "pii_suspected": "pii_suspected_points",
    "amount_deviation": "amount_deviation_points",
}
_RISK_SCORE_NOTE = (
    "リスクスコアは要確認口座の優先順位付けのための指標であり、不正の確定を意味しない。"
)
# 未取込日の照会結果に付与する説明文（モデルが「該当なし」と「データなし」を取り違えないようにする）
NOT_INGESTED_MESSAGE = (
    "指定した取込日付の集計データは存在しません（未取込の日付の可能性があります）。"
    "該当口座や要確認取引が無いという意味ではありません。"
)
# 件数の取り違えと基準値の補足を防ぐため、モデルが値と併せて参照できるよう照会結果に付与する説明文
_QUARANTINE_REASONS_NOTE = (
    "1 件の取引が複数の理由に該当する場合は理由ごとに計上されるため、"
    "理由別件数の合計は隔離件数と一致しないことがある。隔離件数は日次コンプライアンス集計で確認する。"
)
_FLAGGED_TRANSACTIONS_NOTE = (
    "並び順は該当フラグ数の多い順、同数の場合は金額の大きい順。"
    "各リスク種別の判定基準（閾値）は本結果に含まれない。"
)
_DAILY_SUMMARY_NOTE = (
    "frequent_account_count は頻回取引に該当した口座数、その他のリスク種別は取引件数である。"
    "1 件の取引が複数の種別に該当する場合は重複して計上されるため、"
    "合計を要確認件数（flagged_count）として扱わない。"
    "各リスク種別の判定基準（閾値）は本結果に含まれない。"
)
_FORECAST_NOTE = (
    "予測値は直前の取込日の移動平均による単純なベースラインであり、季節性や傾向は考慮しない。"
    "異常判定の基準（閾値）は本結果に含まれない。"
)

_INTEGER_TYPES = frozenset({"tinyint", "smallint", "integer", "bigint"})
_FLOAT_TYPES = frozenset({"float", "real", "double", "decimal"})


class ToolInputError(ValueError):
    """ツール引数の検証エラー（モデルへ日本語メッセージとして返却する）。"""


class ToolExecutionError(RuntimeError):
    """Athena 照会の失敗・時間超過（モデルへ日本語メッセージとして返却する）。"""


class ToolTimeoutError(ToolExecutionError):
    """Athena 照会の時間超過（監査イベントで照会失敗と区別するため）。"""


def new_tool_call_record(name: str, status: str = TOOL_FAILED) -> ToolCallRecord:
    """監査用の実行記録を生成する（未定義のツール名はモデル生成の文字列のため記録しない）。"""
    return ToolCallRecord(name=name if name in _TOOL_NAMES else UNKNOWN, status=status)


def mask_account_id(account_id: str) -> str:
    """口座 ID の数字を末尾 3 桁以外伏字にする（例: ACC-123-4567890 → ACC-***-****890）。"""
    digit_positions = [i for i, ch in enumerate(account_id) if ch.isdigit()]
    keep = set(digit_positions[-3:])
    return "".join("*" if ch.isdigit() and i not in keep else ch for i, ch in enumerate(account_id))


def _validate_date(value: Any) -> str:
    """YYYY-MM-DD 形式かつ実在する日付であることを検証する。"""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ToolInputError("date は YYYY-MM-DD 形式で指定してください。")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ToolInputError("date に実在しない日付が指定されています。") from exc
    return value


def _validate_flag_type(value: Any) -> str:
    if not isinstance(value, str) or value not in FLAG_COLUMNS:
        allowed = ", ".join(FLAG_COLUMNS)
        raise ToolInputError(f"flag_type は {allowed} のいずれかを指定してください。")
    return value


def _validate_limit(
    value: Any, default: int = DEFAULT_FLAGGED_LIMIT, maximum: int = MAX_FLAGGED_LIMIT
) -> int:
    if value is None:
        return default
    # bool は int のサブクラスのため明示的に除外する
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ToolInputError(f"limit は 1〜{maximum} の整数で指定してください。")
    return value


def _validate_min_level(value: Any) -> str:
    if value is None:
        return DEFAULT_MIN_LEVEL
    if not isinstance(value, str) or value not in RISK_LEVEL_FILTERS:
        allowed = ", ".join(RISK_LEVEL_FILTERS)
        raise ToolInputError(f"min_level は {allowed} のいずれかを指定してください。")
    return value


def _reject_unknown_keys(tool_input: dict[str, Any], allowed: set[str]) -> None:
    unknown = sorted(set(tool_input) - allowed)
    if unknown:
        raise ToolInputError(f"未対応の引数が指定されています: {', '.join(unknown)}")


def _quote_literal(value: str) -> str:
    """ExecutionParameters の文字列値を SQL 文字列リテラル形式にする。

    Athena の仕様上、文字列パラメーターは単一引用符で囲んで渡す必要がある。
    Athena はパラメーターを SQL リテラルの文字列として解釈するため、真の型バインドではない。
    本モジュールでは日付形式（数字とハイフンのみ）へ検証済みの値に限定し、それ以外は拒否する。
    """
    if not _DATE_RE.match(value):
        raise ToolInputError("照会パラメーターには検証済みの日付のみ指定できます。")
    return f"'{value}'"


def _convert_value(raw: str | None, column_type: str) -> Any:
    """Athena の文字列結果を列型に応じて JSON 向けの型へ変換する。"""
    if raw is None:
        return None
    base_type = column_type.lower().split("(")[0]
    if base_type in _INTEGER_TYPES:
        return int(raw)
    if base_type in _FLOAT_TYPES:
        return float(raw)
    if base_type == "boolean":
        return raw.lower() == "true"
    return raw


@dataclass(frozen=True)
class AthenaToolSettings:
    """照会ツールの実行先（スキャン量上限付きワークグループ・marts 層の Glue データベース）。"""

    workgroup: str
    database: str


class AthenaToolExecutor:
    """Converse の toolUse を検証し、固定クエリを Athena で実行して toolResult を生成する。

    リクエスト単位で生成し、照会結果をインスタンス外に保持しない（ステートレス）。
    """

    def __init__(
        self,
        athena_client: Any,
        settings: AthenaToolSettings,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        tool_calls: list[ToolCallRecord] | None = None,
    ) -> None:
        self._athena = athena_client
        # 監査イベント用の実行記録の追記先（リクエスト単位で呼び出し元が保持する）
        self._tool_calls = tool_calls if tool_calls is not None else []
        self._settings = settings
        self._sleep = sleep
        self._clock = clock

    @property
    def tool_config(self) -> dict[str, Any]:
        """Converse API の toolConfig（モジュール定数の改変を防ぐため複製を返す）。"""
        return copy.deepcopy(TOOL_CONFIG)

    def execute(
        self, tool_use_id: str, name: str, tool_input: Any, timeout_seconds: float
    ) -> dict[str, Any]:
        """ツールを実行し、Converse API の toolResult ブロックを返す。

        検証エラー・照会失敗もモデルが利用者へ説明できるよう、例外ではなく
        error キーを持つ JSON として返却する
        （toolResult の status 項目は一部モデルのみ対応のため使用しない）。
        """
        record = new_tool_call_record(name)
        self._tool_calls.append(record)
        try:
            payload = self._dispatch(name, tool_input, timeout_seconds, record)
            record.status = TOOL_SUCCEEDED
        except (ToolInputError, ToolExecutionError) as exc:
            if isinstance(exc, ToolInputError):
                record.status = TOOL_REJECTED
            elif isinstance(exc, ToolTimeoutError):
                record.status = TOOL_TIMED_OUT
            LOGGER.warning("ツール実行に失敗しました: tool=%s, reason=%s", name, exc)
            payload = {"error": str(exc)}
        return {"toolResult": {"toolUseId": tool_use_id, "content": [{"json": payload}]}}

    def _dispatch(
        self, name: str, tool_input: Any, timeout_seconds: float, record: ToolCallRecord
    ) -> dict[str, Any]:
        """引数を検証して照会を実行する（record には検証を通過した引数のみを設定する）。"""
        if not isinstance(tool_input, dict):
            raise ToolInputError("ツール引数は JSON オブジェクトで指定してください。")

        if name == TOOL_DAILY_SUMMARY:
            _reject_unknown_keys(tool_input, {"date"})
            target_date = _validate_date(tool_input.get("date"))
            record.arguments = {"date": target_date}
            rows, _ = self._run_query(_SQL_DAILY_SUMMARY, [target_date], timeout_seconds, record)
            record.row_count = len(rows)
            if not rows:
                return {"date": target_date, "found": False, "summary": None}
            return {
                "date": target_date,
                "found": True,
                "summary": rows[0],
                "note": _DAILY_SUMMARY_NOTE,
            }

        if name == TOOL_FLAGGED_TRANSACTIONS:
            _reject_unknown_keys(tool_input, {"date", "flag_type", "limit"})
            target_date = _validate_date(tool_input.get("date"))
            flag_type = _validate_flag_type(tool_input.get("flag_type"))
            limit = _validate_limit(tool_input.get("limit"))
            record.arguments = {"date": target_date, "flag_type": flag_type, "limit": limit}
            sql = _SQL_FLAGGED_TEMPLATE.format(flag_column=FLAG_COLUMNS[flag_type], limit=limit)
            rows, _ = self._run_query(sql, [target_date], timeout_seconds, record)
            record.row_count = len(rows)
            matched = rows[0].pop("matched_count", len(rows)) if rows else 0
            for row in rows[1:]:
                row.pop("matched_count", None)
            for row in rows:
                if isinstance(row.get("account_id"), str):
                    row["account_id"] = mask_account_id(row["account_id"])
            return {
                "date": target_date,
                "flag_type": flag_type,
                "matched_count": matched,
                "returned_count": len(rows),
                "transactions": rows,
                "note": _FLAGGED_TRANSACTIONS_NOTE,
            }

        if name == TOOL_QUARANTINE_REASONS:
            _reject_unknown_keys(tool_input, {"date"})
            target_date = _validate_date(tool_input.get("date"))
            record.arguments = {"date": target_date}
            rows, truncated = self._run_query(
                _SQL_QUARANTINE_REASONS, [target_date], timeout_seconds, record
            )
            record.row_count = len(rows)
            return {
                "date": target_date,
                "reasons": rows,
                "truncated": truncated,
                "note": _QUARANTINE_REASONS_NOTE,
            }

        if name == TOOL_ACCOUNT_RISK_RANKING:
            _reject_unknown_keys(tool_input, {"date", "min_level", "limit"})
            target_date = _validate_date(tool_input.get("date"))
            min_level = _validate_min_level(tool_input.get("min_level"))
            limit = _validate_limit(
                tool_input.get("limit"), DEFAULT_RISK_RANKING_LIMIT, MAX_RISK_RANKING_LIMIT
            )
            record.arguments = {"date": target_date, "min_level": min_level, "limit": limit}
            return self._account_risk_ranking(
                target_date, min_level, limit, timeout_seconds, record
            )

        if name == TOOL_RISK_FORECAST:
            _reject_unknown_keys(tool_input, {"date"})
            target_date = _validate_date(tool_input.get("date"))
            record.arguments = {"date": target_date}
            return self._risk_forecast(target_date, timeout_seconds, record)

        raise ToolInputError(f"未定義のツールです: {name}")

    def _account_risk_ranking(
        self,
        target_date: str,
        min_level: str,
        limit: int,
        timeout_seconds: float,
        record: ToolCallRecord,
    ) -> dict[str, Any]:
        levels = "(" + ", ".join(f"'{level}'" for level in RISK_LEVEL_FILTERS[min_level]) + ")"
        sql = _SQL_RISK_RANKING_TEMPLATE.format(levels=levels, limit=limit)
        started = self._clock()
        rows, _ = self._run_query(sql, [target_date], timeout_seconds, record)
        found = bool(rows)
        if not rows:
            # 2 回の照会の合計がツール 1 回分の制限時間に収まるよう、残り時間のみを与える
            # （不足時は制限時間超過のエラー結果となり、誤解を招く 0 件の回答は返さない）
            remaining = timeout_seconds - (self._clock() - started)
            count_rows, _ = self._run_query(_SQL_RISK_DAY_COUNT, [target_date], remaining, record)
            found = bool(count_rows) and bool(count_rows[0].get("day_account_count"))
        record.row_count = len(rows)
        matched = rows[0].get("matched_count", len(rows)) if rows else 0
        accounts = []
        for row in rows:
            account_id = row.get("account_id")
            accounts.append(
                {
                    "account_id": mask_account_id(account_id)
                    if isinstance(account_id, str)
                    else None,
                    "risk_score": row.get("risk_score"),
                    "risk_level": row.get("risk_level"),
                    "points": {key: row.get(col) for key, col in _RISK_POINT_COLUMNS.items()},
                    "tx_count": row.get("tx_count"),
                    "total_amount_jpy": row.get("total_amount_jpy"),
                }
            )
        payload: dict[str, Any] = {
            "date": target_date,
            # found が false の場合は当日のスコアが存在しない（未取込日）ことを示す
            "found": found,
            "min_level": min_level,
            "matched_count": matched,
            "returned_count": len(accounts),
            "accounts": accounts,
            "note": _RISK_SCORE_NOTE,
        }
        if not found:
            payload["message"] = NOT_INGESTED_MESSAGE
        return payload

    def _risk_forecast(
        self, target_date: str, timeout_seconds: float, record: ToolCallRecord
    ) -> dict[str, Any]:
        rows, _ = self._run_query(_SQL_RISK_FORECAST, [target_date], timeout_seconds, record)
        # 降順で取得した先頭行が指定日でない場合（未取込日・未来日）は該当データなしとする
        if not rows or rows[0].get("partition_date") != target_date:
            record.row_count = 0
            return {
                "date": target_date,
                "found": False,
                "next_day_forecast_flagged_count": None,
                "days": [],
                "message": NOT_INGESTED_MESSAGE,
            }
        record.row_count = len(rows)
        return {
            "date": target_date,
            "found": True,
            "next_day_forecast_flagged_count": rows[0].get("next_day_forecast_flagged_count"),
            "days": list(reversed(rows)),
            "note": _FORECAST_NOTE,
        }

    def _run_query(
        self, sql: str, parameters: list[str], timeout_seconds: float, record: ToolCallRecord
    ) -> tuple[list[dict[str, Any]], bool]:
        """パラメーター化クエリを実行し、期限内に完了した結果を（行一覧, 切り捨て有無）で返す。

        各 API 呼び出しは「最悪所要時間で完了しても期限を超えない」場合にのみ開始するため、
        照会全体の所要時間は timeout_seconds（上限 MAX_QUERY_SECONDS）を超えない。
        """
        deadline = self._clock() + min(timeout_seconds, MAX_QUERY_SECONDS)
        try:
            self._ensure_time_for_call(deadline)
            started = self._athena.start_query_execution(
                QueryString=sql,
                QueryExecutionContext={"Database": self._settings.database},
                WorkGroup=self._settings.workgroup,
                ExecutionParameters=[_quote_literal(p) for p in parameters],
            )
            query_id = started["QueryExecutionId"]
            record.query_execution_ids.append(query_id)
            state, reason = self._wait_for_completion(query_id, deadline)
            if state != "SUCCEEDED":
                LOGGER.warning(
                    "Athena 照会が完了しませんでした: state=%s, reason=%s", state, reason
                )
                raise ToolExecutionError("監査データの照会に失敗しました。")
            self._ensure_time_for_call(deadline)
            result = self._athena.get_query_results(
                QueryExecutionId=query_id, MaxResults=MAX_RESULT_ROWS + 1
            )
        except (ClientError, BotoCoreError) as exc:
            LOGGER.warning("Athena の呼び出しに失敗しました", exc_info=True)
            raise ToolExecutionError("監査データの照会に失敗しました。") from exc
        return _parse_result_set(result.get("ResultSet", {})), bool(result.get("NextToken"))

    def _has_time_for_call(self, deadline: float, extra_seconds: float = 0.0) -> bool:
        """API 呼び出し 1 回分の最悪所要時間（と追加待機時間）が期限内に収まるか。"""
        return self._clock() + extra_seconds + ATHENA_CALL_WORST_CASE_SECONDS <= deadline

    def _ensure_time_for_call(self, deadline: float) -> None:
        if not self._has_time_for_call(deadline):
            raise ToolTimeoutError(_TIME_LIMIT_MESSAGE)

    def _wait_for_completion(self, query_id: str, deadline: float) -> tuple[str, str]:
        """クエリの完了を期限までポーリングし、期限超過時はクエリを停止する。"""
        while True:
            self._ensure_time_for_call(deadline)
            status = self._athena.get_query_execution(QueryExecutionId=query_id)
            state_info = status["QueryExecution"]["Status"]
            state = str(state_info.get("State", ""))
            if state in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                return state, str(state_info.get("StateChangeReason", ""))
            # 次回のポーリングに加え、完了後の結果取得 1 回分の時間が残らない場合は打ち切る
            if not self._has_time_for_call(
                deadline, POLL_INTERVAL_SECONDS + ATHENA_CALL_WORST_CASE_SECONDS
            ):
                self._stop_query(query_id, deadline)
                raise ToolTimeoutError(_TIME_LIMIT_MESSAGE)
            self._sleep(POLL_INTERVAL_SECONDS)

    def _stop_query(self, query_id: str, deadline: float) -> None:
        """期限超過したクエリを停止する。

        停止は回答の時間予算を消費しないよう、期限内に完了できる場合のみ実行する。
        実行できない場合もワークグループのスキャン量上限により課金は抑止される。
        停止失敗は応答を妨げないよう警告ログのみとする。
        """
        if not self._has_time_for_call(deadline):
            LOGGER.warning("残り時間不足のため Athena クエリを停止しません: query_id=%s", query_id)
            return
        try:
            self._athena.stop_query_execution(QueryExecutionId=query_id)
        except (ClientError, BotoCoreError):
            LOGGER.warning(
                "Athena クエリの停止に失敗しました: query_id=%s", query_id, exc_info=True
            )


def _parse_result_set(result_set: dict[str, Any]) -> list[dict[str, Any]]:
    """GetQueryResults の ResultSet（先頭行は列見出し）を辞書の一覧へ変換する。"""
    columns = result_set.get("ResultSetMetadata", {}).get("ColumnInfo", [])
    names = [str(c["Name"]) for c in columns]
    types = [str(c.get("Type", "varchar")) for c in columns]
    rows = result_set.get("Rows", [])[1:]
    parsed: list[dict[str, Any]] = []
    for row in rows:
        values = [cell.get("VarCharValue") for cell in row.get("Data", [])]
        parsed.append(
            {
                name: _convert_value(value, col_type)
                for name, value, col_type in zip(names, values, types, strict=False)
            }
        )
    return parsed
