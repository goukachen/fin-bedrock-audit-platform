"""ローカル事前レビューゲートスクリプト。

本スクリプト自体は標準ライブラリのみで動作し（外部ツールはサブプロセスとして起動する）、
以下の7項目を順次検証する。
1. ハードコードされた認証情報および12桁 AWS Account ID のスキャン
2. FinOps 高コストAWSリソース（RDS / NAT Gateway / KMS CMK）の静的ブロック
3. Terraform フォーマット検査（対象ファイルが存在する場合）
4. Python 静的解析（ruff、対象ファイルが存在する場合）
5. Python 単体テスト（pytest、テストファイルが存在する場合）
6. dbt モデル構築・データテスト（dbt build、dbt_project/ が存在する場合）
   data/mock/ の現在の内容を入力とし、取引 CSV が無い場合のみ固定日付・固定シードで生成する
7. 日本語成果物への中国語（簡体字）混入チェック
   日本語の標準漢字集合（JIS X 0208 および Windows-31J 拡張、cp932 で符号化可能な範囲）に
   含まれない CJK 統合漢字を検出する。日本語と字形が共通する漢字は判別できないため対象外
   SVG は表示・読み上げの対象となる文字（text / title / desc 要素と aria-label 属性）のみを検査する
"""

from __future__ import annotations

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent

SCAN_DIRS = ("infra", "src", "dbt_project", "scripts", "frontend", ".github")
EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    ".terraform",
    ".pytest_cache",
    ".ruff_cache",
    ".build",
}
# デプロイ後にローカル生成される Git 管理対象外の成果物（.gitignore 済み）。
# 実リソースの ARN（Account ID を含む）を保持するのが正常なため走査対象外とする
EXCLUDED_FILE_GLOBS = ("*.tfstate", "*.tfstate.*", "*.tfplan", "terraform.tfvars")
# dbt 実行時に生成される Git 管理対象外の成果物（ログ・コンパイル結果・パッケージ）。
# タイムスタンプ等の 12 桁数値を含み得るため、リポジトリ直下からの相対パスで除外する
EXCLUDED_REL_DIRS = ("dbt_project/target", "dbt_project/logs", "dbt_project/dbt_packages")

AWS_ACCESS_KEY_RE = re.compile(r"AKIA[0-9A-Z]{16}")
AWS_ACCOUNT_ID_RE = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")
FORBIDDEN_TF_RESOURCE_RE = re.compile(
    r'resource\s+"(aws_db_instance|aws_nat_gateway|aws_kms_key)"'
)

# 中国語（簡体字）混入チェックの対象。外部・面接官向けの成果物はすべて日本語で記述する規約のため、
# ドキュメント・コード・IaC・dbt・CI 定義を走査する。
# AGENTS.md および .agents/ の開発運用規約も公開リポジトリで閲覧されるため
# 日本語で記述し、走査対象に含める
CJK_SCAN_DIRS = ("docs", ".agents", *SCAN_DIRS)
CJK_SCAN_ROOT_FILES = (
    "README.md",
    "AGENTS.md",
    "pyproject.toml",
    ".trivyignore",
    ".tflint.hcl",
)
CJK_TEXT_SUFFIXES = {
    ".md",
    ".py",
    ".tf",
    ".hcl",
    ".yml",
    ".yaml",
    ".sql",
    ".toml",
    ".json",
    ".example",
    ".txt",
}
# SVG は XML として解析し、表示・読み上げの対象となる文字のみを検査する（tspan は text に含まれる）
SVG_SUFFIX = ".svg"
SVG_TEXT_TAGS = {"text", "title", "desc"}
# 1 行（SVG は 1 要素・属性）あたりに表示する検出文字数の上限（大量混入時の出力肥大化を防止）
CJK_MAX_CHARS_PER_LINE = 10


def _configure_stdio() -> None:
    """Windows 環境での文字化けを防ぐため標準出力を UTF-8 に設定する。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _iter_files(base_dirs: tuple[str, ...], suffix: str | None = None) -> list[Path]:
    """対象ディレクトリ配下のファイルを除外ディレクトリを除いて列挙する。"""
    results: list[Path] = []
    for rel_dir in base_dirs:
        target = ROOT_DIR / rel_dir
        if not target.exists():
            continue
        for path in sorted(target.rglob("*")):
            if any(part in EXCLUDED_DIRS for part in path.parts):
                continue
            rel_path = path.relative_to(ROOT_DIR).as_posix()
            if any(rel_path == d or rel_path.startswith(f"{d}/") for d in EXCLUDED_REL_DIRS):
                continue
            if not path.is_file():
                continue
            if any(path.match(pattern) for pattern in EXCLUDED_FILE_GLOBS):
                continue
            if suffix is not None and path.suffix != suffix:
                continue
            results.append(path)
    return results


def check_credentials_and_account_id() -> tuple[str, str]:
    """ハードコードされた AWS 認証情報および12桁 Account ID を検出する。"""
    findings: list[str] = []
    files = _iter_files(SCAN_DIRS)
    if not files:
        return "SKIP", "スキャン対象ファイルが存在しません。"

    for file_path in files:
        try:
            text = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            findings.append(f"{file_path.relative_to(ROOT_DIR)}: 読み込みエラー ({exc})")
            continue

        rel_path = file_path.relative_to(ROOT_DIR).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            if AWS_ACCESS_KEY_RE.search(line):
                findings.append(f"{rel_path}:{lineno} AWS Access Key パターンを検出")
            if AWS_ACCOUNT_ID_RE.search(line):
                findings.append(f"{rel_path}:{lineno} 12桁数値（AWS Account ID 疑い）を検出")

    if findings:
        detail = "\n".join(f"  - {item}" for item in findings)
        return "FAIL", f"機密情報・アカウントID疑いを検出:\n{detail}"
    return "PASS", f"{len(files)} ファイルを検査し、機密情報のハードコードなし。"


def check_finops_forbidden_resources() -> tuple[str, str]:
    """FinOps 禁止対象の高コスト Terraform リソース定義を静的ブロックする。"""
    tf_files = _iter_files(("infra",), suffix=".tf")
    if not tf_files:
        return "SKIP", "infra/ 配下に .tf ファイルが存在しません。"

    findings: list[str] = []
    for tf_path in tf_files:
        text = tf_path.read_text(encoding="utf-8", errors="ignore")
        rel_path = tf_path.relative_to(ROOT_DIR).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            match = FORBIDDEN_TF_RESOURCE_RE.search(line)
            if match:
                resource_type = match.group(1)
                findings.append(f"{rel_path}:{lineno} 禁止リソース '{resource_type}' を検出")

    if findings:
        detail = "\n".join(f"  - {item}" for item in findings)
        return "FAIL", f"FinOps 禁止リソースを検出:\n{detail}"
    return "PASS", f"{len(tf_files)} 個の .tf ファイルを検査し、禁止リソースなし。"


def _run_subprocess(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """外部コマンドをリポジトリルートで実行する。"""
    return subprocess.run(
        cmd,
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def check_terraform_fmt() -> tuple[str, str]:
    """Terraform コードのフォーマット準拠を確認する。"""
    tf_files = _iter_files(("infra",), suffix=".tf")
    if not tf_files:
        return "SKIP", "infra/ 配下に .tf ファイルが存在しません。"

    try:
        proc = _run_subprocess(["terraform", "fmt", "-check", "-recursive", "infra/"])
    except FileNotFoundError:
        return "FAIL", "terraform コマンドが見つかりません。"

    if proc.returncode != 0:
        output = (proc.stdout + "\n" + proc.stderr).strip()
        return "FAIL", f"terraform fmt チェック失敗:\n{output}"
    return "PASS", "terraform fmt チェック通過。"


def check_python_lint() -> tuple[str, str]:
    """src/・scripts/・frontend/ 配下の Python ファイルに対して ruff を実行する。"""
    py_files = _iter_files(("src", "scripts", "frontend"), suffix=".py")
    if not py_files:
        return "SKIP", "src/・scripts/・frontend/ 配下に .py ファイルが存在しません。"

    target_paths = [p.relative_to(ROOT_DIR).as_posix() for p in py_files]
    has_pyproject = (ROOT_DIR / "pyproject.toml").exists()
    cmd = (
        ["uv", "run", "ruff", "check", "--output-format=concise", *target_paths]
        if has_pyproject
        else ["uvx", "ruff", "check", "--output-format=concise", *target_paths]
    )
    try:
        proc = _run_subprocess(cmd)
    except FileNotFoundError:
        tool_name = cmd[0]
        return "FAIL", f"{tool_name} コマンドが見つかりません。"

    if proc.returncode != 0:
        output = (proc.stdout + "\n" + proc.stderr).strip()
        return "FAIL", f"ruff チェック失敗:\n{output}"
    return "PASS", f"{len(py_files)} 個の Python ファイルが ruff チェックを通過。"


def check_python_tests() -> tuple[str, str]:
    """src/tests/ 配下にテストファイルが存在する場合のみ pytest を実行する。"""
    tests_dir = ROOT_DIR / "src" / "tests"
    if not tests_dir.exists():
        return "SKIP", "src/tests/ ディレクトリが存在しません。"

    test_files = [
        p
        for p in sorted(tests_dir.rglob("*.py"))
        if not any(part in EXCLUDED_DIRS for part in p.parts)
        and (p.name.startswith("test_") or p.name.endswith("_test.py"))
    ]
    if not test_files:
        return "SKIP", "src/tests/ 配下にテストファイルが存在しません。"

    cmd = ["uv", "run", "pytest", "-q", "--tb=short"]
    try:
        proc = _run_subprocess(cmd)
    except FileNotFoundError:
        return "FAIL", "uv コマンドが見つかりません。"

    if proc.returncode != 0:
        output = (proc.stdout + "\n" + proc.stderr).strip()
        return "FAIL", f"pytest 失敗:\n{output}"
    summary = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "pytest 通過。"
    return "PASS", summary


# dbt 検証用の模擬データ。既存の 1 日分（20261208）に加え、口座リスクスコア・要確認件数予測の
# 検証用に直前 29 日分（20261109〜20261207）を固定シードで生成する
MOCK_SINGLE_DAY = "20261208"
MOCK_HISTORY_END = "20261207"
MOCK_HISTORY_DAYS = 29


def _mock_history_dates() -> list[str]:
    """複数日模擬データの対象日付（YYYYMMDD）を古い順に返す。"""
    end = datetime.strptime(MOCK_HISTORY_END, "%Y%m%d")
    return [
        (end - timedelta(days=offset)).strftime("%Y%m%d")
        for offset in range(MOCK_HISTORY_DAYS - 1, -1, -1)
    ]


def _ensure_mock_transactions() -> str | None:
    """dbt 検証用の模擬取引 CSV のうち欠けているものを、固定日付・固定シードで生成する。

    data/mock/ は Git 管理対象外のため、クローン直後の環境でも同一データで検証できるようにする。
    1 日分のみが残る従来の作業環境でも、複数日分を追加で生成する。
    生成に失敗した場合はエラーメッセージを返す。
    """
    mock_dir = ROOT_DIR / "data" / "mock"

    def missing(date_str: str) -> bool:
        return not (mock_dir / f"daily_transactions_{date_str}.csv").exists()

    commands: list[list[str]] = []
    base = ["uv", "run", "python", "scripts/generate_mock_data.py"]
    if missing(MOCK_SINGLE_DAY):
        commands.append([*base, "--date", MOCK_SINGLE_DAY])
    if any(missing(date_str) for date_str in _mock_history_dates()):
        commands.append(
            [*base, "--date", MOCK_HISTORY_END, "--days", str(MOCK_HISTORY_DAYS)]
        )
    for cmd in commands:
        proc = _run_subprocess(cmd)
        if proc.returncode != 0:
            return (proc.stdout + "\n" + proc.stderr).strip()
    return None


def check_dbt_build() -> tuple[str, str]:
    """ローカルデータレイクを構築し、dbt build（モデル作成とデータテスト）を実行する。"""
    if not (ROOT_DIR / "dbt_project" / "dbt_project.yml").exists():
        return "SKIP", "dbt_project/dbt_project.yml が存在しません。"

    try:
        error = _ensure_mock_transactions()
        if error is not None:
            return "FAIL", f"模擬取引データの生成に失敗:\n{error}"
        proc = _run_subprocess(
            ["uv", "run", "--group", "dbt", "python", "scripts/run_dbt.py", "build"]
        )
    except FileNotFoundError:
        return "FAIL", "uv コマンドが見つかりません。"

    # dbt の色付き出力（ANSI エスケープシーケンス）を除去してから要約・表示する
    output = ANSI_ESCAPE_RE.sub("", proc.stdout + "\n" + proc.stderr).strip()
    if proc.returncode != 0:
        return "FAIL", f"dbt build 失敗:\n{output}"
    done_lines = [line for line in output.splitlines() if "Done. PASS=" in line]
    summary = done_lines[-1].split("Done. ", 1)[1] if done_lines else "dbt build 通過。"
    return "PASS", f"dbt build 通過（{summary}）"


def _is_cjk_ideograph(char: str) -> bool:
    """文字が CJK 統合漢字（拡張 A・互換漢字・拡張 B 以降を含む）であるかを判定する。"""
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x3134F
    )


def find_non_japanese_kanji(text: str) -> list[str]:
    """日本語の標準漢字集合（cp932 で符号化可能な範囲）に含まれない漢字を出現順・重複なしで返す。

    簡体字固有の字形（例: U+8FD9・U+4EEC・U+8BF4）は JIS X 0208 に含まれないため検出される。
    一方、日本語と字形が共通する漢字（例: 国・学）は判別できないため検出対象外となる。
    """
    found: list[str] = []
    for char in text:
        if not _is_cjk_ideograph(char) or char in found:
            continue
        try:
            char.encode("cp932")
        except UnicodeEncodeError:
            found.append(char)
    return found


def _iter_svg_texts(svg_source: str) -> list[tuple[str, str]]:
    """SVG から検査対象の文字を「検出箇所の名称・文字列」の組として文書内の出現順に返す。

    XML として解析できない場合は ET.ParseError を送出する。
    """
    texts: list[tuple[str, str]] = []
    for element in ET.fromstring(svg_source).iter():
        label = element.get("aria-label")
        if label:
            texts.append(("aria-label", label))
        # タグ名は「{名前空間}要素名」の形式で得られるため、要素名のみを比較する
        tag = element.tag.rsplit("}", 1)[-1]
        if tag in SVG_TEXT_TAGS:
            texts.append((f"<{tag}>", "".join(element.itertext())))
    return texts


def check_simplified_chinese() -> tuple[str, str]:
    """日本語成果物に中国語（簡体字）固有の漢字が混入していないかを検査する。"""
    files = [
        path
        for path in _iter_files(CJK_SCAN_DIRS)
        if path.suffix.lower() in (*CJK_TEXT_SUFFIXES, SVG_SUFFIX)
    ]
    files.extend(
        ROOT_DIR / name for name in CJK_SCAN_ROOT_FILES if (ROOT_DIR / name).is_file()
    )
    if not files:
        return "SKIP", "検査対象のテキストファイルが存在しません。"

    findings: list[str] = []
    for file_path in files:
        rel_path = file_path.relative_to(ROOT_DIR).as_posix()
        try:
            text = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            findings.append(f"{rel_path}: UTF-8 として読み込めません")
            continue
        except OSError as exc:
            findings.append(f"{rel_path}: 読み込みエラー ({exc})")
            continue
        # SVG は 1 行に出力されることが多く行番号が役立たないため、検出箇所の要素・属性名を示す
        if file_path.suffix.lower() == SVG_SUFFIX:
            try:
                segments = [(f": {name}", value) for name, value in _iter_svg_texts(text)]
            except ET.ParseError as exc:
                findings.append(f"{rel_path}: SVG として解析できません ({exc})")
                continue
        else:
            segments = [
                (f":{lineno}", line) for lineno, line in enumerate(text.splitlines(), start=1)
            ]
        for location, segment in segments:
            chars = find_non_japanese_kanji(segment)
            if chars:
                shown = "".join(chars[:CJK_MAX_CHARS_PER_LINE])
                findings.append(
                    f"{rel_path}{location} 日本語の標準漢字外の文字を検出「{shown}」"
                )

    if findings:
        detail = "\n".join(f"  - {item}" for item in findings)
        return "FAIL", f"中国語（簡体字）混入の疑いを検出:\n{detail}"
    return "PASS", f"{len(files)} ファイルを検査し、簡体字固有の漢字の混入なし。"


def main() -> int:
    """全ゲートチェックを実行し、サマリーと終了コードを返す。"""
    _configure_stdio()

    checks = [
        ("1. 認証情報・Account ID スキャン", check_credentials_and_account_id),
        ("2. FinOps 高コストリソース静的ブロック", check_finops_forbidden_resources),
        ("3. Terraform フォーマット検査", check_terraform_fmt),
        ("4. Python 静的解析 (ruff)", check_python_lint),
        ("5. Python 単体テスト (pytest)", check_python_tests),
        ("6. dbt モデル構築・データテスト (dbt build)", check_dbt_build),
        ("7. 中国語（簡体字）混入チェック", check_simplified_chinese),
    ]

    has_failure = False
    print("=== Pre-Review Gate Check Summary ===")
    for label, func in checks:
        status, message = func()
        print(f"[{status}] {label}: {message}")
        if status == "FAIL":
            has_failure = True

    overall = "FAIL" if has_failure else "PASS"
    exit_code = 1 if has_failure else 0
    print(f"=== Overall: {overall} (exit_code={exit_code}) ===")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
