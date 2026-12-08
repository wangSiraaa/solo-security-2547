"""见证人交班后查回真实出库记录的命令行入口。

用法：
    python3 -m dye_archive.witness_handover [witness_outbound.jsonl]

默认读取仓库根目录的 witness_outbound.jsonl，重算哈希链并打印按
FZ-E01-20261208 / EWS-01 过滤的查回结果。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .witness import reconcile_ledger_after_handover

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    path = Path(argv[0]) if argv else ROOT / "witness_outbound.jsonl"
    report = reconcile_ledger_after_handover(
        path, freeze_id="FZ-RV101-E01", sample_id="EWS-01")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["chain_ok"] and report["found_records"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
