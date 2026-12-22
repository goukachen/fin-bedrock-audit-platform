"""scripts/generate_mock_audit_logs.py の単体テスト。"""

from __future__ import annotations

import json
from pathlib import Path

from scripts import generate_mock_audit_logs as generator


def _read(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*.json"))
    }


def _events(root: Path) -> list[dict]:
    return [json.loads(text) for name, text in _read(root).items() if name.startswith("chat_")]


def test_output_is_reproducible_and_replaces_previous_files(tmp_path: Path) -> None:
    generator.build_mock_audit_logs(tmp_path)
    first = _read(tmp_path)
    stale = tmp_path / "chat_events" / "dt=2020-01-01" / "stale.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}", encoding="utf-8")

    generator.build_mock_audit_logs(tmp_path)

    assert _read(tmp_path) == first


def test_only_intended_request_is_incomplete(tmp_path: Path) -> None:
    requests, _ = generator.build_mock_audit_logs(tmp_path)
    events = _events(tmp_path)
    received = {e["request_id"] for e in events if e["event_type"] == "request_received"}
    completed = {e["request_id"] for e in events if e["event_type"] == "request_completed"}

    assert len(received) == requests
    assert received - completed == {"mock-incomplete"}
    assert completed <= received


def test_midnight_request_stays_in_received_partition(tmp_path: Path) -> None:
    generator.build_mock_audit_logs(tmp_path)

    path = tmp_path / "chat_events" / "dt=2026-12-07" / "mock-midnight_completed.json"
    event = json.loads(path.read_text(encoding="utf-8"))

    # 2026-12-08 00:00:04 JST に完了しても、受信日のパーティションに置かれる
    assert event["occurred_at"] == "2026-12-07T15:00:04.000+00:00"


def test_cloudtrail_contains_one_duplicate_delivery(tmp_path: Path) -> None:
    _, count = generator.build_mock_audit_logs(tmp_path)
    records = [
        json.loads(line)
        for name, text in _read(tmp_path).items()
        if name.startswith("cloudtrail/")
        for line in text.splitlines()
    ]

    assert len(records) == count
    assert len({r["eventID"] for r in records}) == count - 1
