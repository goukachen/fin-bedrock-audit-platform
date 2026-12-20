"""scripts/build_local_lake.py の単体テスト。

一時ディレクトリに模擬 CSV を配置し、検証 Lambda と同一の規則で
Parquet・隔離 CSV が S3 と同じパーティション構成で出力されることを確認する。
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pyarrow.parquet as pq

from scripts import build_local_lake

HEADER = "tx_id,tx_date,account_id,amount,currency,merchant_name,memo\n"
VALID_ROW = (
    "TX-20261208-00001,2026-12-08T10:00:00+09:00,ACC-100-0000001,12000,JPY,"
    "株式会社テスト商事,通常決済\n"
)
INVALID_ROW = (
    "TX-20261208-00002,2026-12-08T11:00:00+09:00,ACC-100-0000002,金額不明,JPY,"
    "株式会社テスト商事,金額不正\n"
)


def _write_source(source_dir: Path, name: str, body: str) -> None:
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / name).write_text(HEADER + body, encoding="utf-8")


def test_build_lake_writes_partitioned_parquet_and_quarantine(tmp_path: Path) -> None:
    source_dir = tmp_path / "mock"
    lake_dir = tmp_path / "lake"
    _write_source(source_dir, "daily_transactions_20261208.csv", VALID_ROW + INVALID_ROW)

    summaries = build_local_lake.build_lake(source_dir, lake_dir)

    assert [(s.valid_count, s.quarantined_count) for s in summaries] == [(1, 1)]
    parquet_path = lake_dir / "transactions/dt=2026-12-08/daily_transactions_20261208.parquet"
    table = pq.read_table(parquet_path)
    assert table.column("tx_id").to_pylist() == ["TX-20261208-00001"]

    quarantine_path = (
        lake_dir / "quarantine/dt=2026-12-08/daily_transactions_20261208_quarantine.csv"
    )
    rows = list(csv.DictReader(io.StringIO(quarantine_path.read_text(encoding="utf-8"))))
    assert [row["tx_id"] for row in rows] == ["TX-20261208-00002"]
    assert "金額フォーマット不正" in rows[0]["quarantine_reason"]


def test_build_lake_writes_header_only_quarantine_when_all_valid(tmp_path: Path) -> None:
    source_dir = tmp_path / "mock"
    lake_dir = tmp_path / "lake"
    _write_source(source_dir, "daily_transactions_20261208.csv", VALID_ROW)

    build_local_lake.build_lake(source_dir, lake_dir)

    quarantine_path = (
        lake_dir / "quarantine/dt=2026-12-08/daily_transactions_20261208_quarantine.csv"
    )
    lines = quarantine_path.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("tx_id,")
    assert len(lines) == 1


def test_main_returns_error_when_no_source(tmp_path: Path) -> None:
    exit_code = build_local_lake.main(
        ["--source-dir", str(tmp_path / "empty"), "--lake-dir", str(tmp_path / "lake")]
    )

    assert exit_code == 1


def test_build_lake_removes_stale_partitions(tmp_path: Path) -> None:
    source_dir = tmp_path / "mock"
    lake_dir = tmp_path / "lake"
    stale = lake_dir / "transactions/dt=2026-01-01/daily_transactions_20260101.parquet"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"stale")
    _write_source(source_dir, "daily_transactions_20261208.csv", VALID_ROW)

    build_local_lake.build_lake(source_dir, lake_dir)

    assert not stale.parent.exists()
    assert (lake_dir / "transactions/dt=2026-12-08").is_dir()


def test_build_lake_keeps_existing_output_when_no_source(tmp_path: Path) -> None:
    lake_dir = tmp_path / "lake"
    existing = lake_dir / "transactions/dt=2026-12-08/daily_transactions_20261208.parquet"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"existing")

    assert build_local_lake.build_lake(tmp_path / "empty", lake_dir) == []
    assert existing.exists()
