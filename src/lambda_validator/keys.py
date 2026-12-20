"""入力ファイル名から出力先キー（processed / quarantine）を導出するモジュール。

AWS SDK に依存しない純粋関数のみを定義し、検証 Lambda とローカル検証用スクリプト
（scripts/build_local_lake.py）の双方から同一の規則で利用する。
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

_DATE_SUFFIX_RE = re.compile(r"(\d{4})(\d{2})(\d{2})")


def build_output_keys(source_key: str) -> tuple[str, str]:
    """入力 S3 キーから Athena パーティション準拠の出力キー（processed / quarantine）を生成する。

    ファイル名に日付（YYYYMMDD）が含まれない場合は `dt=unknown` パーティションとする。
    """
    filename = PurePosixPath(source_key).name
    stem = PurePosixPath(filename).stem
    match = _DATE_SUFFIX_RE.search(stem)
    partition = (
        f"dt={match.group(1)}-{match.group(2)}-{match.group(3)}"
        if match
        else "dt=unknown"
    )
    processed_key = f"transactions/{partition}/{stem}.parquet"
    quarantine_key = f"quarantine/{partition}/{stem}_quarantine.csv"
    return processed_key, quarantine_key
