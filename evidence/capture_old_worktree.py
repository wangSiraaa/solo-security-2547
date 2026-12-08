"""Capture the original-point worktree contract result before the witness extension.

This script deliberately imports the code checked out at the original commit in
`.worktrees/old-point`, not the modified main worktree.  It writes a small
evidence report into `/workspace/evidence/`.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path

MAIN = Path("/workspace")
OLD_WT = MAIN / ".worktrees" / "old-point"
OUT = MAIN / "evidence" / "old_worktree_findings.json"

sys.path.insert(0, str(OLD_WT))
os.chdir(OLD_WT)

from dye_archive.run_demo import run  # noqa: E402

stdout = io.StringIO()
contract_error: str | None = None
try:
    with contextlib.redirect_stdout(stdout):
        result = run()
except Exception as exc:  # pragma: no cover - evidence capture should be robust
    contract_error = f"{type(exc).__name__}: {exc}"
    result = {}

observed = {
    swatch["base_lot"]
    for order in result.get("second_round", [])
    for swatch in order["swatches"]
}
original_lot_draws = [
    entry for entry in result.get("base_ledger", []) if entry["base_lot"] == "BL-07"
]
replacement_draws = [
    entry for entry in result.get("base_ledger", []) if entry["base_lot"] != "BL-07"
]

# The second commitment pair starts after the first control pair consumed
# 200 mL from the original 250 mL BL-07 container.  The ledger is append-only,
# so find the exact first unauthorized successor draw after BL-07 is exhausted.
bl07_after_first_pair = 250.0 - sum(
    e["ml"] for e in result.get("base_ledger", [])[:4] if e["base_lot"] == "BL-07"
)
second_pair_ledger = result.get("base_ledger", [])[4:]
first_shortage = None
remaining_bl07_at_second = bl07_after_first_pair
for index, entry in enumerate(second_pair_ledger, start=1):
    if entry["base_lot"] == "BL-07":
        remaining_bl07_at_second -= entry["ml"]
    elif first_shortage is None:
        first_shortage = {
            "second_ledger_position": index,
            "entry": entry,
            "original_bl07_remaining_before_draw_ml": round(
                remaining_bl07_at_second + entry["ml"] if False else 0.0, 6
            ),
        }

# Recompute the exact original-batch balance immediately before each second-round
# ledger entry, independent of the old code's silent fallback.
balance = bl07_after_first_pair
trace = []
for pos, entry in enumerate(second_pair_ledger, start=1):
    before = balance
    if entry["base_lot"] == "BL-07":
        balance -= entry["ml"]
    trace.append({
        "position": pos,
        "order": entry["order"],
        "charged_lot": entry["base_lot"],
        "ml": entry["ml"],
        "bl07_balance_before_ml": round(before, 6),
        "bl07_balance_after_ml": round(balance if entry["base_lot"] == "BL-07" else before, 6),
        "would_be_allowed_under_no_substitution": entry["base_lot"] == "BL-07",
    })
    if entry["base_lot"] != "BL-07" and first_shortage is not None:
        first_shortage["original_bl07_remaining_before_draw_ml"] = round(before, 6)

findings = {
    "old_worktree": str(OLD_WT),
    "commit": "bd8b5da",
    "contract_script": str(OLD_WT / "known_issues" / "shared_base.py"),
    "contract_assertion": "second-round swatch base lots must be subset of {'BL-07'}",
    "contract_passes": not observed - {"BL-07"} and contract_error is None,
    "contract_error": contract_error,
    "observed_second_round_lots": sorted(observed),
    "bl07_initial_ml": 250.0,
    "bl07_consumed_by_first_control_pair_ml": 200.0,
    "bl07_remaining_at_start_of_second_pair_ml": bl07_after_first_pair,
    "second_pair_ledger_trace": trace,
    "first_silent_replacement": first_shortage,
    "original_lot_draw_count_all_rounds": len(original_lot_draws),
    "replacement_lot_draw_count": len(replacement_draws),
    "base_lots_remaining_from_old_run": result.get("base_lots_remaining"),
    "dye_remaining_from_old_run": result.get("dye_remaining_ml"),
    "stdout_tail": stdout.getvalue().splitlines()[-30:],
}
OUT.write_text(json.dumps(findings, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({
    "contract_passes": findings["contract_passes"],
    "observed_second_round_lots": findings["observed_second_round_lots"],
    "bl07_remaining_at_start_of_second_pair_ml": findings["bl07_remaining_at_start_of_second_pair_ml"],
    "first_silent_replacement": findings["first_silent_replacement"],
    "report": str(OUT),
}, ensure_ascii=False, indent=2))
