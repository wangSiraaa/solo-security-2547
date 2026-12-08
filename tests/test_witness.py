"""见证冻结、批次政策与单变量留样差异的离线回归测试。"""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from dye_archive.archive import build_world
from dye_archive.lab import ExternalLab, packet_for
from dye_archive.run_demo import (eqh_map, make_orders, run as run_batch_demo,
                                 target_cards)
from dye_archive.witness import (CASE_ID, AccessDenied, OutboundLedger,
                                Principal, ReleaseRuleError, WitnessDesk,
                                WitnessSample, evaluate_retention,
                                reconcile_ledger_after_handover)
from dye_archive.run_witness_demo import run as run_witness_demo


def verified_lab(step_b: float = 0.14) -> ExternalLab:
    world = build_world()
    tubes = ["T-01", "T-02"]
    lab = ExternalLab("TEST-LAB", {"A": 0.02, "B": step_b})
    lab.receive({t: packet_for(world, t) for t in tubes},
                eqh_map(world, tubes), target_cards())
    return lab


class BatchPolicyTests(unittest.TestCase):
    def test_strict_named_lot_stops_at_shortage_and_never_relabels(self):
        lab = verified_lab()
        lab.base_lots = {"BL-07": 120.0, "BL-08": 250.0}
        orders = make_orders("BL-07", allow_base_substitution=False)

        for order in orders:
            lab.run_order(order, {"A": "T-01", "B": "T-02"})

        self.assertEqual(orders[0].order_id, "RV-101")
        self.assertEqual(orders[0].status, "closed")
        self.assertEqual(len(orders[0].swatches), 2)
        self.assertEqual(orders[1].order_id, "RV-102")
        self.assertEqual(orders[1].status, "blocked")
        self.assertEqual(orders[1].swatches, [])
        self.assertEqual(orders[1].doses_used_ml, {})
        self.assertEqual(lab.base_lots["BL-07"], 20.0)
        self.assertEqual({e["base_lot"] for e in lab.base_ledger}, {"BL-07"})
        self.assertTrue(all(
            e["requested_lot"] == "BL-07" and e["substituted"] is False
            for e in lab.base_ledger))

    def test_shared_base_contract_now_uses_only_named_batch_in_second_round(self):
        with contextlib.redirect_stdout(io.StringIO()):
            result = run_batch_demo()
        observed = {
            swatch["base_lot"]
            for order in result["second_round"]
            for swatch in order["swatches"]
        }
        self.assertEqual(observed, {"BL-07"})
        self.assertEqual(
            result["shortage_case"]["orders"][1]["status"], "blocked")


class WitnessAccessAndReleaseTests(unittest.TestCase):
    def _desk(self, tmp: Path) -> tuple[WitnessDesk, Path]:
        ledger_path = tmp / "outbound.jsonl"
        desk = WitnessDesk(ledger=OutboundLedger(ledger_path), route="test")
        witness = Principal("W1", "见证一", "witness",
                            scopes=(CASE_ID,), credential_id="W-CRED-1")
        second_witness = Principal("W2", "见证二", "witness",
                                   scopes=(CASE_ID,), credential_id="W-CRED-2")
        keeper = Principal("K1", "保管员", "custodian",
                           scopes=(f"{CASE_ID}:custody",))
        party = Principal("P1", "委托方", "party", scopes=(CASE_ID,))
        outsider = Principal("X1", "外人", "party", scopes=("OTHER",))
        for principal in (witness, second_witness, keeper, party, outsider):
            desk.add_principal(principal)
        sample = WitnessSample(
            sample_id="S1", name="测试普通合格留样", source_tube="T-01",
            colorant="A", designated_lot="L-A-1", sealed_ml=10.0,
            remaining_ml=10.0, qualified=True,
            leadability={"tube": "T-01", "leadable": True},
            cabinet_id="WC-01", tray="T1", location_code="WC-01/S1",
            formula_id="FORMULA-SEALED", future_exact_lot_required=True,
            future_needs=["次日原批复验"])
        desk.add_sample(sample)
        desk.confirm_physical_count("S1", 10.0, "K1",
                                    "2026-12-08T13:25:00+08:00")
        desk.freeze_sample(
            freeze_id="F1", case_id=CASE_ID, sample_id="S1",
            legal_basis_id="B1", basis_kind="authorized_collection",
            basis_text="测试合法冻结/领用依据", principal_ids=["P1"],
            witness_id="W1", custodian_id="K1", minimum_retain_ml=8.0,
            retain_until="2026-12-09T18:00:00+08:00",
            created_at="2026-12-08T09:00:00+08:00")
        return desk, ledger_path

    def test_real_partial_release_persists_and_handover_reconciles(self):
        with tempfile.TemporaryDirectory() as td:
            desk, path = self._desk(Path(td))
            with self.assertRaises(ReleaseRuleError):
                # 10 - 最低 8 = 仅可放行 2；申请 3 必须被拒。
                desk.release_sample(witness_id="W1", freeze_id="F1",
                                    recipient_id="P1", volume_ml=3.0,
                                    at="2026-12-08T13:40:00+08:00")
            release = desk.release_sample(
                witness_id="W1", freeze_id="F1", recipient_id="P1",
                volume_ml=2.0, at="2026-12-08T13:42:00+08:00")
            self.assertEqual(release["receipt"]["outbound_id"],
                             "OUT-20261208-0001")
            self.assertEqual(release["freeze"]["status"], "partially_released")
            self.assertEqual(release["sample_remaining_ml"], 8.0)
            desk.shift_handover(from_witness_id="W1", to_witness_id="W2",
                                at="2026-12-08T16:30:00+08:00")
            recon = reconcile_ledger_after_handover(path, freeze_id="F1",
                                                    sample_id="S1")
            self.assertTrue(recon["chain_ok"])
            self.assertEqual(recon["record_count"], 1)
            self.assertEqual(len(recon["found_records"]), 1)
            self.assertEqual(recon["found_records"][0]["volume_ml"], 2.0)

    def test_access_boundaries_and_custodian_basis(self):
        with tempfile.TemporaryDirectory() as td:
            desk, _path = self._desk(Path(td))
            basis = desk.get_freeze_basis("K1", "F1")
            self.assertEqual(basis["access_reason"], "assigned_custodian_freeze_basis")
            self.assertEqual(basis["sample"]["location_code"], "WC-01/S1")
            party_basis = desk.get_freeze_basis("P1", "F1")
            self.assertEqual(party_basis["access_reason"], "delegated_party_case_scope")
            self.assertIsNone(party_basis["sample"]["location_code"])
            self.assertIsNone(party_basis["sample"]["formula_id"])
            with self.assertRaises(AccessDenied):
                desk.query_sample_resource("P1", "S1", "storage_location")
            with self.assertRaises(AccessDenied):
                desk.query_sample_resource("P1", "S1", "formula")
            with self.assertRaises(AccessDenied):
                desk.get_freeze_basis("X1", "F1")

    def test_sensitivity_one_variable_changes_retention(self):
        usage_base = evaluate_retention(
            sealed_ml=10.0, used_ml=3.16, requested_ml=3.0,
            witness_qualified=True, co_signed=True, minimum_retain_ml=4.0)
        usage_changed = evaluate_retention(
            sealed_ml=10.0, used_ml=1.84, requested_ml=3.0,
            witness_qualified=True, co_signed=True, minimum_retain_ml=4.0)
        self.assertEqual(usage_base["retained_ml"], 4.0)
        self.assertEqual(usage_changed["retained_ml"], 5.16)
        self.assertNotEqual(usage_base["retained_ml"], usage_changed["retained_ml"])

        qual_base = evaluate_retention(
            sealed_ml=10.0, used_ml=3.16, requested_ml=2.0,
            witness_qualified=True, co_signed=True, minimum_retain_ml=4.0)
        qual_bad = evaluate_retention(
            sealed_ml=10.0, used_ml=3.16, requested_ml=2.0,
            witness_qualified=False, co_signed=True, minimum_retain_ml=4.0)
        self.assertTrue(qual_base["lawful_release"])
        self.assertFalse(qual_bad["lawful_release"])
        self.assertEqual(qual_base["retained_ml"], 4.84)
        self.assertEqual(qual_bad["retained_ml"], 6.84)


class WitnessDemoIntegrationTests(unittest.TestCase):
    def test_full_demo_writes_traceable_release_and_variants(self):
        with tempfile.TemporaryDirectory() as td:
            result = run_witness_demo(Path(td))
            answer = result["answer"]
            self.assertEqual(answer["released_freeze_id"], "FZ-RV101-E01")
            self.assertEqual(answer["outbound_id"], "OUT-20261208-0001")
            self.assertEqual(answer["released_ml"], 12.0)
            self.assertTrue((Path(td) / "witness_result.json").exists())
            self.assertTrue((Path(td) / "witness_outbound.jsonl").exists())
            self.assertTrue((Path(td) / "witness_audit_chain.json").exists())
            self.assertTrue((Path(td) / "witness_handover_report.json").exists())
            recon = result["route_a_separate_scopes"][
                "post_handover_ledger_reconciliation"]
            self.assertTrue(recon["chain_ok"])
            self.assertEqual(len(recon["found_records"]), 1)
            audit_reload = result["route_a_separate_scopes"]["audit_chain_reload"]
            self.assertTrue(audit_reload["chain_ok"])
            self.assertGreater(audit_reload["record_count"], 10)
            access = result["route_a_separate_scopes"]["access_checks"]
            self.assertTrue(any(not c["allowed"] and "保管位置" in c["denied"]
                                for c in access))
            self.assertTrue(any(not c["allowed"] and "配方" in c["denied"]
                                for c in access))
            sens = result["sensitivity"]
            self.assertEqual(sens["usage_only_change"]["retained_delta_ml"], 1.16)
            self.assertEqual(
                sens["qualification_only_change"]["retained_delta_ml"], 2.0)
            route_b = result["route_b_preserve_then_next_day"]
            self.assertTrue(route_b["ledger_reconciliation"]["chain_ok"])
            self.assertEqual(len(route_b["ledger_reconciliation"]["found_records"]), 1)


if __name__ == "__main__":
    unittest.main()
