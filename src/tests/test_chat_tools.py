"""監査データ照会ツール（chat_api.tools）と tool use ループ（chat_api.assistant）の単体テスト。

Athena・Bedrock・DynamoDB はすべて moto / unittest.mock で置き換え、実 AWS へは接続しない。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from chat_api.assistant import (
    CONVERSE_WORST_CASE_SECONDS,
    FINALIZE_RESERVE_SECONDS,
    MAX_TOOL_ROUNDS,
    REQUEST_BUDGET_SECONDS,
    TOOL_ROUND_LIMIT_REPLY,
    TOOL_TIME_LIMIT_REPLY,
    Deadline,
    build_system_prompt,
    generate_reply,
)
from chat_api.handler import AwsClients, ChatSettings, handle_request
from chat_api.tools import (
    ATHENA_CALL_WORST_CASE_SECONDS,
    NOT_INGESTED_MESSAGE,
    TOOL_ACCOUNT_RISK_RANKING,
    TOOL_CONFIG,
    TOOL_DAILY_SUMMARY,
    TOOL_FLAGGED_TRANSACTIONS,
    TOOL_QUARANTINE_REASONS,
    TOOL_RISK_FORECAST,
    AthenaToolExecutor,
    AthenaToolSettings,
    mask_account_id,
)

WORKGROUP = "test-workgroup"
DATABASE = "test_marts"
TABLE_NAME = "test-chat-history"
USER_ID = "user-a-sub-0001"
SESSION_ID = "session-0001"
ATHENA_SETTINGS = AthenaToolSettings(workgroup=WORKGROUP, database=DATABASE)

SETTINGS = ChatSettings(
    table_name=TABLE_NAME,
    ttl_attribute_name="ttl",
    retention_days=30,
    model_id="apac.amazon.nova-lite-v1:0",
    guardrail_id="gr-test",
    guardrail_version="1",
    output_guardrail_id="gr-output-test",
    output_guardrail_version="2",
    alert_topic_arn=f"arn:aws:sns:ap-northeast-1:{'0' * 12}:test-alerts",
    audit_log_bucket="test-audit-logs",
    athena_workgroup=WORKGROUP,
    athena_database=DATABASE,
)


# ---------------------------------------------------------------------------
# テスト用ヘルパー
# ---------------------------------------------------------------------------


class FakeClock:
    """呼び出しごとに手動で進める単調時計。"""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _result_set(columns: list[tuple[str, str]], rows: list[list[str | None]]) -> dict[str, Any]:
    """GetQueryResults 形式の応答（先頭行は列見出し）を生成する。"""
    header = {"Data": [{"VarCharValue": name} for name, _ in columns]}
    data_rows = [{"Data": [{} if v is None else {"VarCharValue": v} for v in row]} for row in rows]
    return {
        "ResultSet": {
            "Rows": [header, *data_rows],
            "ResultSetMetadata": {
                "ColumnInfo": [{"Name": name, "Type": col_type} for name, col_type in columns]
            },
        }
    }


def _athena_mock(
    result: dict[str, Any] | None = None, states: list[str] | None = None
) -> MagicMock:
    """指定した状態遷移と結果を返す Athena クライアントの Mock。"""
    athena = MagicMock()
    athena.start_query_execution.return_value = {"QueryExecutionId": "qid-0001"}
    athena.get_query_execution.side_effect = [
        {"QueryExecution": {"Status": {"State": state}}} for state in (states or ["SUCCEEDED"])
    ]
    athena.get_query_results.return_value = result or _result_set([], [])
    return athena


def _executor(athena: Any, clock: FakeClock | None = None) -> AthenaToolExecutor:
    clock = clock or FakeClock()
    return AthenaToolExecutor(
        athena, ATHENA_SETTINGS, sleep=lambda s: clock.advance(s), clock=clock
    )


def _payload(tool_result: dict[str, Any]) -> dict[str, Any]:
    return tool_result["toolResult"]["content"][0]["json"]


def _tool_use_response(*calls: tuple[str, str, dict[str, Any]], text: str = "") -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"text": text}] if text else []
    content += [{"toolUse": {"toolUseId": i, "name": n, "input": a}} for i, n, a in calls]
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": "tool_use",
    }


def _text_response(text: str) -> dict[str, Any]:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
    }


SUMMARY_COLUMNS = [
    ("partition_date", "date"),
    ("source_row_count", "bigint"),
    ("processed_count", "bigint"),
    ("quarantined_count", "bigint"),
    ("quarantine_rate", "double"),
    ("total_amount_jpy", "bigint"),
    ("high_value_count", "bigint"),
    ("late_night_count", "bigint"),
    ("frequent_account_count", "bigint"),
    ("pii_suspected_count", "bigint"),
    ("flagged_count", "bigint"),
]
SUMMARY_ROW = ["2026-12-08", "100", "90", "10", "0.1", "12345678", "20", "15", "5", "3", "50"]


# ---------------------------------------------------------------------------
# 口座 ID の伏字化
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ACC-123-4567890", "ACC-***-****890"),
        ("1234", "*234"),
        ("AB", "AB"),
    ],
)
def test_mask_account_id_keeps_only_last_three_digits(raw: str, expected: str) -> None:
    assert mask_account_id(raw) == expected


# ---------------------------------------------------------------------------
# ツール定義・引数検証
# ---------------------------------------------------------------------------


def test_tool_config_defines_exactly_five_fixed_tools() -> None:
    """モデルに提供するツールは固定 5 種のみで、SQL を受け取る引数を持たないことを確認する。"""
    specs = [t["toolSpec"] for t in TOOL_CONFIG["tools"]]
    assert [s["name"] for s in specs] == [
        TOOL_DAILY_SUMMARY,
        TOOL_FLAGGED_TRANSACTIONS,
        TOOL_QUARANTINE_REASONS,
        TOOL_ACCOUNT_RISK_RANKING,
        TOOL_RISK_FORECAST,
    ]
    for spec in specs:
        properties = spec["inputSchema"]["json"]["properties"]
        assert set(properties) <= {"date", "flag_type", "limit", "min_level"}


@pytest.mark.parametrize(
    ("name", "tool_input", "message"),
    [
        (TOOL_DAILY_SUMMARY, {"date": "2026/12/08"}, "YYYY-MM-DD"),
        (TOOL_DAILY_SUMMARY, {"date": "2026-02-30"}, "実在しない日付"),
        (TOOL_DAILY_SUMMARY, {"date": "2026-12-08' OR '1'='1"}, "YYYY-MM-DD"),
        (TOOL_DAILY_SUMMARY, {"date": 20261208}, "YYYY-MM-DD"),
        (TOOL_DAILY_SUMMARY, {}, "YYYY-MM-DD"),
        (TOOL_DAILY_SUMMARY, {"date": "2026-12-08", "sql": "DROP TABLE x"}, "未対応の引数"),
        (TOOL_FLAGGED_TRANSACTIONS, {"date": "2026-12-08", "flag_type": "memo"}, "flag_type"),
        (TOOL_FLAGGED_TRANSACTIONS, {"date": "2026-12-08"}, "flag_type"),
        (
            TOOL_FLAGGED_TRANSACTIONS,
            {"date": "2026-12-08", "flag_type": "any", "limit": 0},
            "limit",
        ),
        (
            TOOL_FLAGGED_TRANSACTIONS,
            {"date": "2026-12-08", "flag_type": "any", "limit": 21},
            "limit",
        ),
        (
            TOOL_FLAGGED_TRANSACTIONS,
            {"date": "2026-12-08", "flag_type": "any", "limit": True},
            "limit",
        ),
        (
            TOOL_FLAGGED_TRANSACTIONS,
            {"date": "2026-12-08", "flag_type": "any", "limit": "5"},
            "limit",
        ),
        (TOOL_QUARANTINE_REASONS, {"date": "2026-13-01"}, "実在しない日付"),
        (TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07", "min_level": "HIGH"}, "min_level"),
        (TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07", "min_level": "高"}, "min_level"),
        (TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07", "min_level": 1}, "min_level"),
        (TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07", "limit": 0}, "limit"),
        (TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07", "limit": 21}, "limit"),
        (TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07", "limit": True}, "limit"),
        (TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07", "limit": "5"}, "limit"),
        (TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07", "flag_type": "any"}, "未対応の引数"),
        (TOOL_ACCOUNT_RISK_RANKING, {}, "YYYY-MM-DD"),
        (TOOL_RISK_FORECAST, {"date": "2026-12-07", "limit": 7}, "未対応の引数"),
        (TOOL_RISK_FORECAST, {"date": "12/07/2026"}, "YYYY-MM-DD"),
        ("run_sql", {"query": "SELECT * FROM t"}, "未定義のツール"),
        (TOOL_DAILY_SUMMARY, ["2026-12-08"], "JSON オブジェクト"),
    ],
)
def test_invalid_tool_input_is_rejected_without_query(
    name: str, tool_input: Any, message: str
) -> None:
    """不正な引数は Athena を呼び出さずにエラー結果として返却されることを確認する。"""
    athena = _athena_mock()

    result = _executor(athena).execute("tu-1", name, tool_input, timeout_seconds=5)

    assert result["toolResult"]["toolUseId"] == "tu-1"
    assert message in _payload(result)["error"]
    athena.start_query_execution.assert_not_called()


# ---------------------------------------------------------------------------
# Athena 照会
# ---------------------------------------------------------------------------


def test_daily_summary_uses_parameterized_query_on_workgroup() -> None:
    """日付はクエリ文字列に埋め込まず ExecutionParameters で渡し、型変換して返すことを確認する。"""
    athena = _athena_mock(_result_set(SUMMARY_COLUMNS, [SUMMARY_ROW]))

    result = _executor(athena).execute(
        "tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}, timeout_seconds=5
    )

    kwargs = athena.start_query_execution.call_args.kwargs
    assert kwargs["WorkGroup"] == WORKGROUP
    assert kwargs["QueryExecutionContext"] == {"Database": DATABASE}
    assert kwargs["ExecutionParameters"] == ["'2026-12-08'"]
    assert "2026-12-08" not in kwargs["QueryString"]
    assert "mart_daily_compliance_summary" in kwargs["QueryString"]
    payload = _payload(result)
    assert payload["found"] is True
    assert payload["summary"]["source_row_count"] == 100
    assert payload["summary"]["quarantine_rate"] == pytest.approx(0.1)
    assert payload["summary"]["flagged_count"] == 50


def test_daily_summary_reports_not_found_for_empty_result() -> None:
    athena = _athena_mock(_result_set(SUMMARY_COLUMNS, []))

    payload = _payload(
        _executor(athena).execute(
            "tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-01-01"}, timeout_seconds=5
        )
    )

    assert payload == {"date": "2026-01-01", "found": False, "summary": None}


def test_flagged_transactions_masks_account_and_never_selects_memo() -> None:
    """要確認取引は口座 ID を伏字化し、備考欄（memo）を照会・返却しないことを確認する。"""
    columns = [
        ("tx_id", "varchar"),
        ("account_id", "varchar"),
        ("amount_jpy", "bigint"),
        ("merchant_name", "varchar"),
        ("transacted_at_jst", "varchar"),
        ("is_high_value", "boolean"),
        ("is_late_night", "boolean"),
        ("is_frequent_account", "boolean"),
        ("is_pii_suspected", "boolean"),
        ("risk_flag_count", "integer"),
        ("matched_count", "bigint"),
    ]
    rows = [
        ["TX-1", "ACC-101-1234567", "450000", "テスト商店", "2026-12-08 02:10:00.000"]
        + ["true", "true", "false", "false", "2", "7"],
        ["TX-2", "ACC-102-7654321", "320000", "サンプル株式会社", "2026-12-08 13:00:00.000"]
        + ["true", "false", "false", "false", "1", "7"],
    ]
    athena = _athena_mock(_result_set(columns, rows))

    result = _executor(athena).execute(
        "tu-1",
        TOOL_FLAGGED_TRANSACTIONS,
        {"date": "2026-12-08", "flag_type": "high_value", "limit": 2},
        timeout_seconds=5,
    )

    query = athena.start_query_execution.call_args.kwargs["QueryString"]
    assert "memo" not in query.lower()
    assert "is_high_value" in query
    assert "LIMIT 2" in query
    payload = _payload(result)
    assert payload["matched_count"] == 7
    assert payload["returned_count"] == 2
    accounts = [t["account_id"] for t in payload["transactions"]]
    assert accounts == ["ACC-***-****567", "ACC-***-****321"]
    assert all("matched_count" not in t for t in payload["transactions"])
    assert all("memo" not in t for t in payload["transactions"])
    assert payload["transactions"][0]["is_high_value"] is True
    assert payload["transactions"][0]["risk_flag_count"] == 2
    assert "1234567" not in json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize(
    ("tool", "tool_input", "expected"),
    [
        (
            TOOL_DAILY_SUMMARY,
            {"date": "2026-12-08"},
            ["該当した口座数", "重複して計上", "判定基準"],
        ),
        (
            TOOL_FLAGGED_TRANSACTIONS,
            {"date": "2026-12-08", "flag_type": "any"},
            ["該当フラグ数の多い順", "判定基準"],
        ),
        (TOOL_QUARANTINE_REASONS, {"date": "2026-12-08"}, ["隔離件数と一致しない"]),
    ],
)
def test_tool_results_explain_overlapping_counts_and_missing_criteria(
    tool: str, tool_input: dict[str, Any], expected: list[str]
) -> None:
    """件数の重複計上と判定基準の非収録を、照会結果の説明文でモデルへ伝えることを確認する。"""
    athena = _athena_mock(_result_set([("tx_id", "varchar")], [["TX-1"]]))

    payload = _payload(_executor(athena).execute("tu-1", tool, tool_input, timeout_seconds=5))

    assert all(phrase in payload["note"] for phrase in expected)


def test_tool_system_prompt_forbids_summing_counts_and_guessing_criteria() -> None:
    """理由別・種別件数の合算と、判定基準の推測による補足を禁止する指示を確認する。"""
    with_tools = build_system_prompt(True, date(2026, 12, 22))[0]["text"]
    without_tools = build_system_prompt(False, date(2026, 12, 22))[0]["text"]

    assert "合計して隔離件数や要確認件数として説明せず" in with_tools
    assert "頻回取引は取引件数ではなく口座数" in with_tools
    assert "本システムのリスク種別・異常判定の基準" in with_tools
    assert "一般的な値や推測で補足せず" in with_tools
    # 基準の補足の禁止が、法令や一般的な監査観点の質問への回答拒否につながらないようにする
    assert "法令や一般的な監査観点に関する質問には通常どおり回答し" in with_tools
    assert "合計して隔離件数" not in without_tools


def test_flagged_transactions_uses_default_limit() -> None:
    athena = _athena_mock()

    _executor(athena).execute(
        "tu-1", TOOL_FLAGGED_TRANSACTIONS, {"date": "2026-12-08", "flag_type": "any"}, 5
    )

    query = athena.start_query_execution.call_args.kwargs["QueryString"]
    assert "is_flagged" in query
    assert "LIMIT 10" in query


def test_quarantine_reason_summary_reads_new_mart() -> None:
    columns = [
        ("quarantine_reason", "varchar"),
        ("quarantined_count", "bigint"),
        ("quarantined_tx_share", "double"),
    ]
    athena = _athena_mock(
        _result_set(columns, [["金額フォーマット不正（正の整数のみ許可）", "4", "0.4"]])
    )

    payload = _payload(
        _executor(athena).execute(
            "tu-1", TOOL_QUARANTINE_REASONS, {"date": "2026-12-08"}, timeout_seconds=5
        )
    )

    assert (
        "mart_quarantine_reason_summary"
        in (athena.start_query_execution.call_args.kwargs["QueryString"])
    )
    assert payload["truncated"] is False
    assert payload["reasons"] == [
        {
            "quarantine_reason": "金額フォーマット不正（正の整数のみ許可）",
            "quarantined_count": 4,
            "quarantined_tx_share": pytest.approx(0.4),
        }
    ]


def test_query_timeout_stops_query_and_returns_error() -> None:
    """制限時間内に完了しないクエリは停止し、エラー結果を返すことを確認する。"""
    athena = _athena_mock(states=["RUNNING"] * 100)
    clock = FakeClock()

    result = _executor(athena, clock).execute(
        "tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}, timeout_seconds=6.0
    )

    assert "制限時間内に完了しませんでした" in _payload(result)["error"]
    athena.stop_query_execution.assert_called_once_with(QueryExecutionId="qid-0001")
    athena.get_query_results.assert_not_called()
    assert clock.now <= 6.0


def test_no_query_when_no_time_left() -> None:
    athena = _athena_mock()

    result = _executor(athena).execute(
        "tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}, timeout_seconds=0
    )

    assert "制限時間内に完了しませんでした" in _payload(result)["error"]
    athena.start_query_execution.assert_not_called()


def test_failed_query_returns_error() -> None:
    athena = _athena_mock(states=["FAILED"])

    result = _executor(athena).execute(
        "tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}, timeout_seconds=5
    )

    assert _payload(result) == {"error": "監査データの照会に失敗しました。"}
    athena.get_query_results.assert_not_called()


def test_athena_client_error_returns_error() -> None:
    athena = MagicMock()
    athena.start_query_execution.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
        "StartQueryExecution",
    )

    result = _executor(athena).execute(
        "tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}, timeout_seconds=5
    )

    assert _payload(result) == {"error": "監査データの照会に失敗しました。"}


@pytest.fixture
def aws_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")
    with mock_aws():
        yield


def test_requests_are_valid_for_real_athena_api(aws_env: None) -> None:
    """moto の Athena で、リクエストが botocore のパラメーター検証を通過することを確認する。"""
    athena = boto3.client("athena", region_name="ap-northeast-1")
    athena.create_work_group(
        Name=WORKGROUP,
        Configuration={"ResultConfiguration": {"OutputLocation": "s3://results/query-results/"}},
    )

    payload = _payload(
        AthenaToolExecutor(athena, ATHENA_SETTINGS).execute(
            "tu-1",
            TOOL_FLAGGED_TRANSACTIONS,
            {"date": "2026-12-08", "flag_type": "pii_suspected", "limit": 20},
            timeout_seconds=5,
        )
    )

    assert payload["returned_count"] == 0
    assert payload["matched_count"] == 0


# ---------------------------------------------------------------------------
# tool use ループ（assistant.generate_reply）
# ---------------------------------------------------------------------------


def _fake_executor() -> MagicMock:
    executor = MagicMock()
    executor.tool_config = TOOL_CONFIG
    executor.execute.side_effect = lambda tool_use_id, name, tool_input, timeout: {
        "toolResult": {"toolUseId": tool_use_id, "content": [{"json": {"name": name}}]}
    }
    return executor


USER_MESSAGES = [{"role": "user", "content": [{"text": "12月8日の隔離理由を教えて"}]}]


def test_tool_loop_returns_final_answer_after_tool_result() -> None:
    bedrock = MagicMock()
    bedrock.converse.side_effect = [
        _tool_use_response(("tu-1", TOOL_QUARANTINE_REASONS, {"date": "2026-12-08"})),
        _text_response("<thinking>集計結果を確認する</thinking>金額フォーマット不正が 4 件です。"),
    ]
    executor = _fake_executor()
    messages = list(USER_MESSAGES)

    reply = generate_reply(bedrock, "model", messages, tool_executor=executor)

    assert reply == "金額フォーマット不正が 4 件です。"
    assert messages == USER_MESSAGES  # 呼び出し元のメッセージ列は変更しない
    first, second = bedrock.converse.call_args_list
    assert first.kwargs["toolConfig"] == TOOL_CONFIG
    assert "本日の日付" in first.kwargs["system"][0]["text"]
    sent = second.kwargs["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert sent[2]["content"][0]["toolResult"]["toolUseId"] == "tu-1"
    executor.execute.assert_called_once()


def test_tool_loop_stops_after_max_rounds() -> None:
    """ツール要求が上限回数を超えて続く場合は打ち切って案内文を返すことを確認する。"""
    bedrock = MagicMock()
    bedrock.converse.return_value = _tool_use_response(
        ("tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"})
    )
    executor = _fake_executor()

    reply = generate_reply(
        bedrock, "model", USER_MESSAGES, tool_executor=executor, deadline=Deadline(1000)
    )

    assert reply == TOOL_ROUND_LIMIT_REPLY
    assert executor.execute.call_count == MAX_TOOL_ROUNDS
    assert bedrock.converse.call_count == MAX_TOOL_ROUNDS + 1


def test_tool_calls_per_round_are_capped_but_all_answered() -> None:
    bedrock = MagicMock()
    calls = [(f"tu-{i}", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}) for i in range(5)]
    bedrock.converse.side_effect = [_tool_use_response(*calls), _text_response("回答")]
    executor = _fake_executor()

    generate_reply(bedrock, "model", USER_MESSAGES, tool_executor=executor, deadline=Deadline(1000))

    assert executor.execute.call_count == 3
    results = bedrock.converse.call_args_list[1].kwargs["messages"][2]["content"]
    assert [r["toolResult"]["toolUseId"] for r in results] == [f"tu-{i}" for i in range(5)]
    assert "上限" in results[4]["toolResult"]["content"][0]["json"]["error"]


def test_tool_loop_respects_deadline() -> None:
    """次のモデル呼び出しと最終処理の時間が残らない場合は照会を打ち切ることを確認する。"""
    clock = FakeClock()
    deadline = Deadline(CONVERSE_WORST_CASE_SECONDS + FINALIZE_RESERVE_SECONDS + 1, clock=clock)
    bedrock = MagicMock()

    def _slow_converse(**kwargs: Any) -> dict[str, Any]:
        clock.advance(5)
        return _tool_use_response(("tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}))

    bedrock.converse.side_effect = _slow_converse
    executor = _fake_executor()

    reply = generate_reply(
        bedrock, "model", USER_MESSAGES, tool_executor=executor, deadline=deadline
    )

    assert reply == TOOL_TIME_LIMIT_REPLY
    assert bedrock.converse.call_count == 1
    # ツールへ渡す制限時間は、次の Converse と最終処理の確保時間を差し引いた値（負値なら照会しない）
    timeout = executor.execute.call_args.args[3]
    assert timeout == pytest.approx(1 - 5)


def test_without_tool_executor_no_tool_config_is_sent() -> None:
    bedrock = MagicMock()
    bedrock.converse.return_value = _text_response("一般的な回答")

    assert generate_reply(bedrock, "model", USER_MESSAGES) == "一般的な回答"
    assert "toolConfig" not in bedrock.converse.call_args.kwargs
    assert "本日の日付" not in bedrock.converse.call_args.kwargs["system"][0]["text"]


# ---------------------------------------------------------------------------
# handler 統合（Guardrail・会話履歴との連携）
# ---------------------------------------------------------------------------


@pytest.fixture
def table(aws_env: None) -> Any:
    dynamodb = boto3.resource("dynamodb", region_name="ap-northeast-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _chat_event(message: str) -> dict[str, Any]:
    return {
        "version": "2.0",
        "routeKey": "POST /chat",
        "requestContext": {"authorizer": {"jwt": {"claims": {"sub": USER_ID}}}},
        "body": json.dumps({"message": message, "session_id": SESSION_ID}, ensure_ascii=False),
        "isBase64Encoded": False,
    }


def _guardrail(masked_output: str | None = None) -> Any:
    def _apply(**kwargs: Any) -> dict[str, Any]:
        if kwargs["source"] == "OUTPUT" and masked_output is not None:
            return {
                "action": "GUARDRAIL_INTERVENED",
                "outputs": [{"text": masked_output}],
                "assessments": [
                    {
                        "sensitiveInformationPolicy": {
                            "piiEntities": [{"type": "NAME", "action": "ANONYMIZED"}]
                        }
                    }
                ],
            }
        return {"action": "NONE", "outputs": [], "assessments": [{}]}

    return _apply


def test_handler_runs_tools_and_saves_only_masked_final_reply(table: Any) -> None:
    """ツール結果を踏まえた最終回答に出力側 Guardrail を適用し、マスキング後の本文のみ保存する。"""
    bedrock = MagicMock()
    bedrock.apply_guardrail.side_effect = _guardrail(
        masked_output="担当者 {NAME} の確認対象は 50 件です。"
    )
    bedrock.converse.side_effect = [
        _tool_use_response(("tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"})),
        _text_response("担当者 山田太郎 の確認対象は 50 件です。"),
    ]
    athena = _athena_mock(_result_set(SUMMARY_COLUMNS, [SUMMARY_ROW]))
    clients = AwsClients(
        table=table, bedrock=bedrock, sns=MagicMock(), audit_s3=MagicMock(), athena=athena
    )

    response = handle_request(_chat_event("12月8日の要確認件数は？"), SETTINGS, clients)

    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["reply"] == "担当者 {NAME} の確認対象は 50 件です。"
    athena.start_query_execution.assert_called_once()
    items = sorted(table.scan()["Items"], key=lambda i: i["sk"])
    contents = [i["content"] for i in items]
    assert contents == ["12月8日の要確認件数は？", "担当者 {NAME} の確認対象は 50 件です。"]
    assert all("toolResult" not in c and "山田太郎" not in c for c in contents)


def test_handler_disables_tools_without_athena_settings(table: Any) -> None:
    bedrock = MagicMock()
    bedrock.apply_guardrail.side_effect = _guardrail()
    bedrock.converse.return_value = _text_response("一般的な回答")
    settings = ChatSettings(**{**SETTINGS.__dict__, "athena_workgroup": "", "athena_database": ""})
    clients = AwsClients(
        table=table, bedrock=bedrock, sns=MagicMock(), audit_s3=MagicMock(), athena=MagicMock()
    )

    response = handle_request(_chat_event("監査観点を教えて"), settings, clients)

    assert response["statusCode"] == 200
    assert "toolConfig" not in bedrock.converse.call_args.kwargs


def _slow_athena(clock: FakeClock, states: list[str]) -> MagicMock:
    """各 API 呼び出しが最悪所要時間を要する Athena の Mock（呼び出しごとに時計を進める）。"""
    state_iter = iter(states)

    def _slow(response: Any) -> Any:
        def _call(**kwargs: Any) -> Any:
            clock.advance(ATHENA_CALL_WORST_CASE_SECONDS)
            return response() if callable(response) else response

        return _call

    athena = MagicMock()
    athena.start_query_execution.side_effect = _slow({"QueryExecutionId": "qid-0001"})
    athena.get_query_execution.side_effect = _slow(
        lambda: {"QueryExecution": {"Status": {"State": next(state_iter)}}}
    )
    athena.get_query_results.side_effect = _slow(_result_set(SUMMARY_COLUMNS, [SUMMARY_ROW]))
    athena.stop_query_execution.side_effect = _slow({})
    return athena


@pytest.mark.parametrize("states", [["RUNNING"] * 10, ["SUCCEEDED"]])
def test_slow_athena_calls_never_exceed_timeout(states: list[str]) -> None:
    """API 呼び出し自体が遅延しても、照会全体が指定の制限時間を超えないことを確認する。"""
    clock = FakeClock()
    athena = _slow_athena(clock, states)

    result = _executor(athena, clock).execute(
        "tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}, timeout_seconds=5.0
    )

    assert "制限時間内に完了しませんでした" in _payload(result)["error"]
    assert clock.now <= 5.0
    # 停止を実行すると期限を超える場合は停止しない（スキャン量上限で課金を抑止）
    athena.stop_query_execution.assert_not_called()


def test_typical_query_latency_completes_within_tool_timeout() -> None:
    """dev 環境の実測に近い遅延（API 1 回 0.3 秒、照会完了まで約 1.2 秒）で照会が成功する。

    ツールへ与える時間が 6 秒程度でも、ポーリングが早期に打ち切られないことを確認する
    （最悪所要時間の見積もりが過大だと通常の照会まで制限時間超過となる不具合の回帰テスト）。
    """
    clock = FakeClock()
    started_at: list[float] = []

    def _start(**kwargs: Any) -> dict[str, Any]:
        clock.advance(0.3)
        started_at.append(clock.now)
        return {"QueryExecutionId": "qid-0001"}

    def _status(**kwargs: Any) -> dict[str, Any]:
        clock.advance(0.3)
        state = "SUCCEEDED" if clock.now - started_at[0] >= 1.2 else "RUNNING"
        return {"QueryExecution": {"Status": {"State": state}}}

    def _results(**kwargs: Any) -> dict[str, Any]:
        clock.advance(0.3)
        return _result_set(SUMMARY_COLUMNS, [SUMMARY_ROW])

    athena = MagicMock()
    athena.start_query_execution.side_effect = _start
    athena.get_query_execution.side_effect = _status
    athena.get_query_results.side_effect = _results

    result = _executor(athena, clock).execute(
        "tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}, timeout_seconds=6.0
    )

    assert "error" not in _payload(result)
    athena.stop_query_execution.assert_not_called()


def test_tool_loop_with_slow_dependencies_leaves_finalize_reserve() -> None:
    """Converse・Athena がともに遅延しても、最終処理の確保時間を残して回答を返すことを確認する。"""
    clock = FakeClock()
    deadline = Deadline(REQUEST_BUDGET_SECONDS, clock=clock)
    athena = _slow_athena(clock, ["SUCCEEDED"] * 10)
    bedrock = MagicMock()

    def _converse(**kwargs: Any) -> dict[str, Any]:
        clock.advance(3.0)
        return _tool_use_response(("tu-1", TOOL_DAILY_SUMMARY, {"date": "2026-12-08"}))

    bedrock.converse.side_effect = _converse

    reply = generate_reply(
        bedrock, "model", USER_MESSAGES, tool_executor=_executor(athena, clock), deadline=deadline
    )

    assert reply == TOOL_TIME_LIMIT_REPLY
    athena.start_query_execution.assert_called()
    # 最後のモデル呼び出しが最悪所要時間を要しても、最終処理の確保時間が残る
    assert deadline.remaining() >= FINALIZE_RESERVE_SECONDS + CONVERSE_WORST_CASE_SECONDS - 3.0


def test_quarantine_reasons_marks_truncated_results() -> None:
    athena = _athena_mock(_result_set([("quarantine_reason", "varchar")], [["理由"]]))
    athena.get_query_results.return_value["NextToken"] = "next"

    payload = _payload(
        _executor(athena).execute(
            "tu-1", TOOL_QUARANTINE_REASONS, {"date": "2026-12-08"}, timeout_seconds=5
        )
    )

    assert payload["truncated"] is True


# ---------------------------------------------------------------------------
# 口座リスクスコア・要確認件数予測
# ---------------------------------------------------------------------------

RANKING_COLUMNS = [
    ("account_id", "varchar"),
    ("risk_score", "double"),
    ("risk_level", "varchar"),
    ("high_value_points", "double"),
    ("late_night_points", "double"),
    ("frequent_account_points", "double"),
    ("pii_suspected_points", "double"),
    ("amount_deviation_points", "double"),
    ("tx_count", "bigint"),
    ("total_amount_jpy", "bigint"),
    ("matched_count", "bigint"),
]

FORECAST_COLUMNS = [
    ("partition_date", "date"),
    ("flagged_count", "bigint"),
    ("baseline_flagged_count", "double"),
    ("baseline_stddev", "double"),
    ("deviation", "double"),
    ("is_anomalous", "boolean"),
    ("next_day_forecast_flagged_count", "double"),
    ("high_risk_account_count", "bigint"),
]


def _forecast_row(day: str, flagged: str, next_day: str) -> list[str | None]:
    return [day, flagged, "50.0", "3.0", "1.0", "false", next_day, "1"]


def test_account_risk_ranking_masks_account_and_filters_level() -> None:
    """口座リスクスコアは区分を固定値で絞り込み、口座 ID を伏字化し、明細列を照会しない。"""
    rows = [
        ["ACC-125-5614226", "85.0", "high", "20.0", "15.0", "20.0", "0.0", "30.0", "6", "2100000"]
        + ["3"],
        ["ACC-754-2867825", "45.0", "medium", "20.0", "0.0", "0.0", "0.0", "25.0", "2", "800000"]
        + ["3"],
    ]
    athena = _athena_mock(_result_set(RANKING_COLUMNS, rows))

    result = _executor(athena).execute(
        "tu-1", TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-07"}, timeout_seconds=5
    )

    kwargs = athena.start_query_execution.call_args.kwargs
    query = kwargs["QueryString"]
    assert "mart_account_risk_scores" in query
    assert "risk_level IN ('high', 'medium')" in query
    assert "LIMIT 10" in query
    assert kwargs["ExecutionParameters"] == ["'2026-12-07'"]
    for column in ("memo", "merchant_name", "tx_id", "transacted_at"):
        assert column not in query.lower()
    payload = _payload(result)
    assert payload["found"] is True
    assert athena.start_query_execution.call_count == 1
    assert payload["min_level"] == "medium"
    assert payload["matched_count"] == 3
    assert payload["returned_count"] == 2
    first = payload["accounts"][0]
    assert first["account_id"] == "ACC-***-****226"
    assert first["risk_score"] == pytest.approx(85.0)
    assert first["points"] == {
        "high_value": 20.0,
        "late_night": 15.0,
        "frequent_account": 20.0,
        "pii_suspected": 0.0,
        "amount_deviation": 30.0,
    }
    assert "matched_count" not in first
    assert "不正の確定" in payload["note"]
    assert "5614226" not in json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize(
    ("min_level", "levels"),
    [("high", "('high')"), ("medium", "('high', 'medium')"), ("low", "('high', 'medium', 'low')")],
)
def test_account_risk_ranking_level_filter_and_limit(min_level: str, levels: str) -> None:
    # 該当 0 件のため当日行数の照会が続く（2 回目も空結果のため未取込日として扱われる）
    athena = _athena_mock(states=["SUCCEEDED", "SUCCEEDED"])

    payload = _payload(
        _executor(athena).execute(
            "tu-1",
            TOOL_ACCOUNT_RISK_RANKING,
            {"date": "2026-12-07", "min_level": min_level, "limit": 20},
            timeout_seconds=5,
        )
    )

    query = athena.start_query_execution.call_args_list[0].kwargs["QueryString"]
    assert f"risk_level IN {levels}" in query
    assert "LIMIT 20" in query
    assert payload["matched_count"] == 0
    assert payload["accounts"] == []
    assert payload["found"] is False


def test_risk_forecast_returns_ascending_window_and_next_day() -> None:
    """予測は指定日を最終日とする直近 7 取込日を昇順で返し、翌取込日の予測値を併記する。"""
    rows = [
        _forecast_row(f"2026-12-{day:02d}", str(40 + day), f"{45 + day}.5")
        for day in range(7, 0, -1)
    ]
    athena = _athena_mock(_result_set(FORECAST_COLUMNS, rows))

    payload = _payload(
        _executor(athena).execute(
            "tu-1", TOOL_RISK_FORECAST, {"date": "2026-12-07"}, timeout_seconds=5
        )
    )

    kwargs = athena.start_query_execution.call_args.kwargs
    assert "mart_daily_risk_forecast" in kwargs["QueryString"]
    assert "LIMIT 7" in kwargs["QueryString"]
    assert kwargs["ExecutionParameters"] == ["'2026-12-07'"]
    assert payload["found"] is True
    assert [d["partition_date"] for d in payload["days"]] == [
        f"2026-12-{day:02d}" for day in range(1, 8)
    ]
    assert payload["next_day_forecast_flagged_count"] == pytest.approx(52.5)
    assert payload["days"][-1]["is_anomalous"] is False
    assert "移動平均" in payload["note"]
    assert "異常判定の基準" in payload["note"]


def test_risk_forecast_reports_not_found_when_date_missing() -> None:
    """指定日の行が存在しない場合は、過去日の行があっても該当データなしとして返す。"""
    rows = [_forecast_row("2026-12-08", "50", "48.0"), _forecast_row("2026-12-07", "47", "46.0")]
    athena = _athena_mock(_result_set(FORECAST_COLUMNS, rows))

    payload = _payload(
        _executor(athena).execute(
            "tu-1", TOOL_RISK_FORECAST, {"date": "2026-12-20"}, timeout_seconds=5
        )
    )

    assert payload == {
        "date": "2026-12-20",
        "found": False,
        "next_day_forecast_flagged_count": None,
        "days": [],
        "message": NOT_INGESTED_MESSAGE,
    }


def test_risk_tool_requests_are_valid_for_real_athena_api(aws_env: None) -> None:
    """moto の Athena で、新ツールのリクエストが botocore のパラメーター検証を通過する。"""
    athena = boto3.client("athena", region_name="ap-northeast-1")
    athena.create_work_group(
        Name=WORKGROUP,
        Configuration={"ResultConfiguration": {"OutputLocation": "s3://results/query-results/"}},
    )
    executor = AthenaToolExecutor(athena, ATHENA_SETTINGS)

    ranking = _payload(
        executor.execute(
            "tu-1",
            TOOL_ACCOUNT_RISK_RANKING,
            {"date": "2026-12-07", "min_level": "high", "limit": 5},
            timeout_seconds=5,
        )
    )
    forecast = _payload(
        executor.execute("tu-2", TOOL_RISK_FORECAST, {"date": "2026-12-07"}, timeout_seconds=5)
    )

    assert ranking["returned_count"] == 0
    assert forecast["found"] is False


def _two_query_athena(first: dict[str, Any], second: dict[str, Any]) -> MagicMock:
    athena = _athena_mock(states=["SUCCEEDED", "SUCCEEDED"])
    athena.get_query_results.side_effect = [first, second]
    return athena


def test_account_risk_ranking_distinguishes_missing_date_from_no_match() -> None:
    """該当口座 0 件の場合は当日の行数を照会し、未取込日（found: false）と区別する。"""
    count_columns = [("day_account_count", "bigint")]
    missing = _two_query_athena(
        _result_set(RANKING_COLUMNS, []), _result_set(count_columns, [["0"]])
    )
    no_match = _two_query_athena(
        _result_set(RANKING_COLUMNS, []), _result_set(count_columns, [["80"]])
    )

    missing_payload = _payload(
        _executor(missing).execute(
            "tu-1", TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-20"}, timeout_seconds=5
        )
    )
    no_match_payload = _payload(
        _executor(no_match).execute(
            "tu-1",
            TOOL_ACCOUNT_RISK_RANKING,
            {"date": "2026-12-08", "min_level": "high"},
            timeout_seconds=5,
        )
    )

    assert missing_payload["found"] is False
    assert missing_payload["accounts"] == []
    assert "未取込" in missing_payload["message"]
    assert "message" not in no_match_payload
    assert no_match_payload["found"] is True
    assert no_match_payload["matched_count"] == 0
    count_call = missing.start_query_execution.call_args_list[1].kwargs
    assert "count(*)" in count_call["QueryString"].lower()
    assert "mart_account_risk_scores" in count_call["QueryString"]
    assert count_call["ExecutionParameters"] == ["'2026-12-20'"]


def test_account_risk_ranking_count_query_shares_tool_timeout() -> None:
    """当日行数の追加照会は 1 回目の照会の残り時間内でのみ実行し、ツールの制限時間を超えない。"""
    clock = FakeClock()
    athena = _slow_athena(clock, ["SUCCEEDED", "SUCCEEDED"])
    athena.get_query_results.side_effect = lambda **_: (
        clock.advance(ATHENA_CALL_WORST_CASE_SECONDS) or _result_set(RANKING_COLUMNS, [])
    )

    result = _executor(athena, clock).execute(
        "tu-1", TOOL_ACCOUNT_RISK_RANKING, {"date": "2026-12-20"}, timeout_seconds=7.0
    )

    assert clock.now <= 7.0
    assert "制限時間内に完了しませんでした" in _payload(result)["error"]
    assert athena.start_query_execution.call_count == 1
