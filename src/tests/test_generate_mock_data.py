"""scripts/generate_mock_data.py（複数日生成を含む）の単体テスト。"""

from __future__ import annotations

import csv
import hashlib
from collections import Counter, defaultdict
from pathlib import Path

import pytest

from scripts import generate_mock_data

# 複数日生成の追加前に --date 20261208（既定シード）で生成した出力の SHA-256
_BASELINE_SHA256 = {
    "daily_transactions_20261208.csv": (
        "eb5ea22de1d7abe9fff605029c3b8668c81296c8ec0ae3b9580958c0c7e86a90"
    ),
    "audit_notes_20261208.csv": "be387446abef760761a1b790f6daa834c4c6bbf93bf95a3dab47506e2c72971a",
}


def _read_transactions(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fp:
        return list(csv.DictReader(fp))


def _generate(tmp_path: Path, *args: str) -> Path:
    out = tmp_path / "mock"
    assert generate_mock_data.main([*args, "--output-dir", str(out)]) == 0
    return out


def test_single_day_output_is_unchanged(tmp_path: Path) -> None:
    out = _generate(tmp_path, "--date", "20261208")
    for name, expected in _BASELINE_SHA256.items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == expected


def test_multi_day_generates_consecutive_files(tmp_path: Path) -> None:
    out = _generate(tmp_path, "--date", "20261207", "--days", "29")
    tx_files = sorted(p.name for p in out.glob("daily_transactions_*.csv"))
    note_files = sorted(out.glob("audit_notes_*.csv"))
    assert len(tx_files) == 29
    assert tx_files[0] == "daily_transactions_20261109.csv"
    assert tx_files[-1] == "daily_transactions_20261207.csv"
    assert len(note_files) == 29


def test_multi_day_has_recurring_accounts(tmp_path: Path) -> None:
    out = _generate(tmp_path, "--date", "20261207", "--days", "29")
    days_by_account: dict[str, set[str]] = defaultdict(set)
    for path in out.glob("daily_transactions_*.csv"):
        for row in _read_transactions(path):
            days_by_account[row["account_id"]].add(path.name)
    recurring = [acc for acc, days in days_by_account.items() if len(days) >= 5]
    assert len(recurring) >= 10


@pytest.mark.parametrize("day", ["20261207", "20261123"])
def test_multi_day_embeds_spikes(tmp_path: Path, day: str) -> None:
    # 20261109 から数えて 15 日目は 20261123
    out = _generate(tmp_path, "--date", "20261207", "--days", "29")
    rows = _read_transactions(out / f"daily_transactions_{day}.csv")
    high_counts = Counter(
        row["account_id"]
        for row in rows
        if row["amount"].isdigit() and int(row["amount"]) >= 450000
    )
    spiking = [acc for acc, count in high_counts.items() if count >= 4]
    assert len(spiking) == 2


def test_multi_day_tx_ids_are_unique_except_intended_duplicates(tmp_path: Path) -> None:
    out = _generate(tmp_path, "--date", "20261207", "--days", "3")
    for path in out.glob("daily_transactions_*.csv"):
        rows = _read_transactions(path)
        duplicates = [tx for tx, n in Counter(r["tx_id"] for r in rows).items() if n > 1]
        # 重複は品質異常レコード（冪等性検証用）として意図的に埋め込んだもののみ
        assert len(duplicates) == 2


def test_multi_day_is_reproducible(tmp_path: Path) -> None:
    first = _generate(tmp_path / "a", "--date", "20261207", "--days", "5")
    second = _generate(tmp_path / "b", "--date", "20261207", "--days", "5")
    for path in first.iterdir():
        assert path.read_bytes() == (second / path.name).read_bytes()


@pytest.mark.parametrize("days", ["0", "-1"])
def test_days_must_be_positive(tmp_path: Path, days: str) -> None:
    with pytest.raises(SystemExit) as exc:
        generate_mock_data.main(["--date", "20261207", "--days", days])
    assert exc.value.code == 2
