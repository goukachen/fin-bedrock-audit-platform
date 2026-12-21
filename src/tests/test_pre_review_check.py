"""scripts/pre_review_check.py の中国語（簡体字）混入チェックの単体テスト。

本ファイル自体が検査対象となるため、簡体字はソース上に直接記述せず Unicode エスケープで表現する。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import pre_review_check

# 簡体字固有の字形（U+8FD9・U+4EEC・U+8BF4・U+65F6）
SIMPLIFIED_SAMPLE = "\u8fd9\u4eec\u8bf4\u65f6"


def test_find_non_japanese_kanji_detects_simplified_only_characters() -> None:
    found = pre_review_check.find_non_japanese_kanji(f"検証{SIMPLIFIED_SAMPLE}{SIMPLIFIED_SAMPLE}")

    assert found == list(SIMPLIFIED_SAMPLE)


@pytest.mark.parametrize(
    "text",
    [
        "金融取引データの品質検証と隔離処理を実行する。",
        "会話履歴は 30 日で自動削除（TTL）し、個人情報はマスキングする。",
        "髙橋・﨑山",  # Windows-31J 拡張漢字（人名で使用される異体字）
        "ASCII only, カタカナ、ひらがな、記号「」・。",
    ],
)
def test_find_non_japanese_kanji_ignores_japanese_text(text: str) -> None:
    assert pre_review_check.find_non_japanese_kanji(text) == []


@pytest.fixture
def fake_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(pre_review_check, "ROOT_DIR", tmp_path)
    return tmp_path


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_check_simplified_chinese_passes_for_japanese_artifacts(fake_root: Path) -> None:
    _write(fake_root / "README.md", "# 金融取引データ統合基盤\n")
    _write(fake_root / "docs" / "basic_design.md", "基本設計書\n")
    _write(fake_root / "infra" / "main.tf", '# 日本語コメント\nlocals { a = "b" }\n')

    status, message = pre_review_check.check_simplified_chinese()

    assert status == "PASS"
    assert "3 ファイル" in message


def test_check_simplified_chinese_reports_file_and_line(fake_root: Path) -> None:
    _write(fake_root / "docs" / "handover.md", f"一行目\n二行目{SIMPLIFIED_SAMPLE}\n")
    schema_yml = fake_root / "dbt_project" / "models" / "schema.yml"
    _write(schema_yml, f"description: {SIMPLIFIED_SAMPLE}\n")

    status, message = pre_review_check.check_simplified_chinese()

    assert status == "FAIL"
    assert f"docs/handover.md:2 日本語の標準漢字外の文字を検出「{SIMPLIFIED_SAMPLE}」" in message
    assert "dbt_project/models/schema.yml:1" in message


def test_check_simplified_chinese_skips_excluded_and_out_of_scope_files(fake_root: Path) -> None:
    _write(fake_root / "README.md", "日本語\n")
    # 生成物・対象外の拡張子・対象外ディレクトリは走査しない
    _write(fake_root / "dbt_project" / "target" / "compiled.sql", SIMPLIFIED_SAMPLE)
    _write(fake_root / "src" / "__pycache__" / "cache.py", SIMPLIFIED_SAMPLE)
    _write(fake_root / "src" / "sample.csv", SIMPLIFIED_SAMPLE)
    _write(fake_root / "data" / "mock" / "notes.md", SIMPLIFIED_SAMPLE)

    status, _ = pre_review_check.check_simplified_chinese()

    assert status == "PASS"


def _svg(body: str, attrs: str = "") -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>{body}</svg>'


@pytest.mark.parametrize(
    ("svg", "location"),
    [
        (_svg(f"<g><text>{SIMPLIFIED_SAMPLE}</text></g>"), "<text>"),
        (_svg(f"<text>検証<tspan>{SIMPLIFIED_SAMPLE}</tspan></text>"), "<text>"),
        (_svg(f"<text><tspan>検証</tspan>{SIMPLIFIED_SAMPLE}</text>"), "<text>"),
        (_svg(f"<title>{SIMPLIFIED_SAMPLE}</title>"), "<title>"),
        (_svg(f"<desc>{SIMPLIFIED_SAMPLE}</desc>"), "<desc>"),
        (_svg("", f'aria-label="{SIMPLIFIED_SAMPLE}"'), "aria-label"),
        (_svg(f'<g aria-label="{SIMPLIFIED_SAMPLE}"/>'), "aria-label"),
        # 数値文字参照で記述された文字も、画面上の表示と同じ文字として検出する
        (_svg("<text>&#x8fd9;&#x4eec;&#x8bf4;&#x65f6;</text>"), "<text>"),
    ],
)
def test_check_simplified_chinese_reports_svg_text(
    fake_root: Path, svg: str, location: str
) -> None:
    _write(fake_root / "docs" / "images" / "chart.svg", svg)

    status, message = pre_review_check.check_simplified_chinese()

    assert status == "FAIL"
    assert (
        f"docs/images/chart.svg: {location} 日本語の標準漢字外の文字を検出「{SIMPLIFIED_SAMPLE}」"
        in message
    )


@pytest.mark.parametrize("name", ["chart.SVG", "notes.MD"])
def test_check_simplified_chinese_scans_uppercase_suffix(fake_root: Path, name: str) -> None:
    # 拡張子が大文字のファイルも検査対象とする
    _write(fake_root / "docs" / name, _svg(f"<text>{SIMPLIFIED_SAMPLE}</text>"))

    status, message = pre_review_check.check_simplified_chinese()

    assert status == "FAIL"
    assert f"docs/{name}" in message


def test_check_simplified_chinese_passes_for_japanese_svg(fake_root: Path) -> None:
    body = "<title>構成図</title><desc>取込の流れ</desc><text>品質<tspan>検証</tspan></text>"
    _write(fake_root / "docs" / "images" / "chart.svg", _svg(body, 'aria-label="概要図"'))

    status, message = pre_review_check.check_simplified_chinese()

    assert status == "PASS"
    assert "1 ファイル" in message


def test_check_simplified_chinese_fails_on_malformed_svg(fake_root: Path) -> None:
    _write(fake_root / "docs" / "images" / "broken.svg", "<svg><text>検証</svg>")

    status, message = pre_review_check.check_simplified_chinese()

    assert status == "FAIL"
    assert "docs/images/broken.svg: SVG として解析できません" in message


def test_check_simplified_chinese_scans_agent_governance_rules(fake_root: Path) -> None:
    # 開発運用規約（AGENTS.md・.agents/）も公開されるため日本語であることを検査する
    _write(fake_root / "AGENTS.md", f"規約\n{SIMPLIFIED_SAMPLE}\n")
    _write(fake_root / ".agents" / "rules" / "guardrails.md", SIMPLIFIED_SAMPLE)

    status, message = pre_review_check.check_simplified_chinese()

    assert status == "FAIL"
    assert "AGENTS.md:2" in message
    assert ".agents/rules/guardrails.md:1" in message


def test_check_simplified_chinese_fails_on_non_utf8_file(fake_root: Path) -> None:
    target = fake_root / "docs" / "legacy.md"
    target.parent.mkdir(parents=True)
    target.write_bytes("日本語".encode("cp932"))

    status, message = pre_review_check.check_simplified_chinese()

    assert status == "FAIL"
    assert "docs/legacy.md: UTF-8 として読み込めません" in message


def test_check_simplified_chinese_skips_when_no_files(fake_root: Path) -> None:
    status, _ = pre_review_check.check_simplified_chinese()

    assert status == "SKIP"


def _mock_file(root: Path, date_str: str) -> None:
    _write(root / "data" / "mock" / f"daily_transactions_{date_str}.csv", "tx_id\n")


def _record_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(pre_review_check, "_run_subprocess", fake_run)
    return calls


def test_ensure_mock_transactions_generates_missing_history(
    fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_file(fake_root, "20261208")
    calls = _record_calls(monkeypatch)

    assert pre_review_check._ensure_mock_transactions() is None

    assert len(calls) == 1
    assert calls[0][-4:] == ["--date", "20261207", "--days", "29"]


def test_ensure_mock_transactions_generates_both_when_empty(
    fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_calls(monkeypatch)

    assert pre_review_check._ensure_mock_transactions() is None

    assert [cmd[-2:] for cmd in calls] == [["--date", "20261208"], ["--days", "29"]]


def test_ensure_mock_transactions_skips_when_complete(
    fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_file(fake_root, "20261208")
    for day in range(9, 31):
        _mock_file(fake_root, f"202611{day:02d}")
    for day in range(1, 8):
        _mock_file(fake_root, f"202612{day:02d}")
    calls = _record_calls(monkeypatch)

    assert pre_review_check._ensure_mock_transactions() is None

    assert calls == []
