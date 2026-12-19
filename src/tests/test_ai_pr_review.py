"""scripts/ai_pr_review.py の LLM 応答処理に対する単体テスト。

外部 API へは接続せず、`_http_json` をモックして応答パターンを再現する。
"""

from __future__ import annotations

from typing import Any

import pytest

from scripts import ai_pr_review


def _install_fake_http(
    monkeypatch: pytest.MonkeyPatch, response: dict[str, Any]
) -> list[dict[str, Any]]:
    """`_http_json` を固定応答のモックに差し替え、呼び出し引数の記録先を返す。"""
    calls: list[dict[str, Any]] = []

    def fake_http_json(url: str, **kwargs: Any) -> dict[str, Any]:
        calls.append({"url": url, **kwargs})
        return response

    monkeypatch.setattr(ai_pr_review, "_http_json", fake_http_json)
    return calls


def _call(**overrides: Any) -> str:
    params: dict[str, Any] = {
        "prompt": "差分テキスト",
        "api_url": "https://example.invalid/v1/chat/completions",
        "model": "qwen4-max",
        "api_key": "dummy-key",
    }
    params.update(overrides)
    return ai_pr_review.request_ai_review(**params)


def test_returns_content_and_uses_default_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _install_fake_http(
        monkeypatch,
        {"choices": [{"message": {"content": "  ### 1. 総合判定  "}, "finish_reason": "stop"}]},
    )

    assert _call() == "### 1. 総合判定"
    payload = calls[0]["payload"]
    assert payload["max_tokens"] == ai_pr_review.DEFAULT_LLM_MAX_TOKENS
    assert "enable_thinking" not in payload
    assert calls[0]["timeout"] == ai_pr_review.DEFAULT_LLM_TIMEOUT_SECONDS


def test_enable_thinking_is_sent_only_when_specified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _install_fake_http(
        monkeypatch,
        {"choices": [{"message": {"content": "本文"}, "finish_reason": "stop"}]},
    )

    _call(enable_thinking=False, max_tokens=4096)

    assert calls[0]["payload"]["enable_thinking"] is False
    assert calls[0]["payload"]["max_tokens"] == 4096


def test_empty_content_with_length_reports_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_http(
        monkeypatch,
        {
            "choices": [
                {
                    "message": {"content": "", "reasoning_content": "推論過程" * 50},
                    "finish_reason": "length",
                }
            ],
            "usage": {"completion_tokens": 1800},
        },
    )

    with pytest.raises(RuntimeError) as exc_info:
        _call(max_tokens=1800)

    message = str(exc_info.value)
    assert "finish_reason='length'" in message
    assert "max_tokens=1800" in message
    assert "reasoning_content 文字数=200" in message
    assert "LLM_MAX_TOKENS" in message
    assert "LLM_ENABLE_THINKING=false" in message


def test_null_content_is_treated_as_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_http(
        monkeypatch,
        {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]},
    )

    with pytest.raises(RuntimeError, match="応答本文が空です"):
        _call()


def test_content_parts_list_is_joined(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_http(
        monkeypatch,
        {
            "choices": [
                {
                    "message": {
                        "content": [
                            {"type": "text", "text": "### 1. "},
                            {"type": "text", "text": "総合判定"},
                        ]
                    },
                    "finish_reason": "stop",
                }
            ]
        },
    )

    assert _call() == "### 1. 総合判定"


def test_truncated_content_gets_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_http(
        monkeypatch,
        {"choices": [{"message": {"content": "途中まで"}, "finish_reason": "length"}]},
    )

    result = _call()

    assert result.startswith("途中まで")
    assert "打ち切られている可能性" in result


def test_missing_choices_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_http(monkeypatch, {"choices": []})

    with pytest.raises(RuntimeError, match="choices"):
        _call()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("true", True),
        ("ON", True),
        ("false", False),
        ("0", False),
        ("不明", None),
    ],
)
def test_parse_bool_env(raw: str | None, expected: bool | None) -> None:
    assert ai_pr_review._parse_bool_env(raw) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 8192), ("", 8192), ("abc", 8192), ("-1", 8192), ("0", 8192), ("4096", 4096)],
)
def test_parse_positive_int_env(raw: str | None, expected: int) -> None:
    assert ai_pr_review._parse_positive_int_env(raw, 8192) == expected
