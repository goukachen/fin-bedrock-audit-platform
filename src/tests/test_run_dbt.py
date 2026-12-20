"""scripts/run_dbt.py の単体テスト（子プロセスは起動せず、組み立て結果のみ検証する）。"""

from __future__ import annotations

import sys

from scripts import run_dbt


def test_child_env_forces_utf8_mode() -> None:
    env = run_dbt.build_child_env({"PATH": "x", "PYTHONUTF8": "0"})

    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PATH"] == "x"


def test_default_commands_build_lake_then_dbt_build() -> None:
    commands = run_dbt.build_commands([], skip_lake=False)

    assert len(commands) == 2
    lake_command, lake_cwd = commands[0]
    assert lake_command[0] == sys.executable
    assert lake_command[1].endswith("build_local_lake.py")
    assert lake_cwd == run_dbt.REPO_ROOT

    dbt_command, dbt_cwd = commands[1]
    assert dbt_command[1:] == ["-c", run_dbt.DBT_ENTRYPOINT, "build", "--profiles-dir", "."]
    assert dbt_cwd == run_dbt.DBT_PROJECT_DIR


def test_skip_lake_and_custom_dbt_args() -> None:
    commands = run_dbt.build_commands(["test", "--profiles-dir", "custom"], skip_lake=True)

    assert len(commands) == 1
    assert commands[0][0][3:] == ["test", "--profiles-dir", "custom"]


def test_parse_args_separates_dbt_arguments() -> None:
    args, dbt_args = run_dbt.parse_args(["--skip-lake", "test", "--select", "staging"])

    assert args.skip_lake is True
    assert dbt_args == ["test", "--select", "staging"]
