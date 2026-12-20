"""scripts/pre_review_check.py の中国語（簡体字）混入チェックの単体テスト。

本ファイル自体が検査対象となるため、簡体字はソース上に直接記述せず Unicode エスケープで表現する。
"""

from __future__ import annotations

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
    # 開発者向け規約・生成物・対象外の拡張子・対象外ディレクトリは走査しない
    _write(fake_root / "AGENTS.md", SIMPLIFIED_SAMPLE)
    _write(fake_root / "dbt_project" / "target" / "compiled.sql", SIMPLIFIED_SAMPLE)
    _write(fake_root / "src" / "__pycache__" / "cache.py", SIMPLIFIED_SAMPLE)
    _write(fake_root / "src" / "image.svg", SIMPLIFIED_SAMPLE)
    _write(fake_root / "data" / "mock" / "notes.md", SIMPLIFIED_SAMPLE)

    status, _ = pre_review_check.check_simplified_chinese()

    assert status == "PASS"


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
