"""独立核验见证出库台账与审计封存链（双方/交班后均可运行）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .witness import (reconcile_ledger_after_handover, verify_exported_chain)

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    outbound = Path(argv[0]) if argv else ROOT / "witness_outbound.jsonl"
    audit = Path(argv[1]) if len(argv) > 1 else ROOT / "witness_audit_chain.json"
    report = {
        "outbound": reconcile_ledger_after_handover(
            outbound, freeze_id="FZ-RV101-E01", sample_id="EWS-01"),
        "audit": verify_exported_chain(audit),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["outbound"]["chain_ok"] and report["outbound"]["found_records"] \
        and report["audit"]["chain_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
