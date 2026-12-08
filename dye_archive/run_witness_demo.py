"""端到端见证演示：同批承诺证据 + 双方核对 + 一次真实合法释放 + 交班查回。

运行：
    python3 -m dye_archive.run_witness_demo
    python3 -m dye_archive.witness_handover

输出：
    witness_result.json          完整判定、权限检查、单变量差异、两条路线
    witness_outbound.jsonl       选定路线 A 的追加式真实出库哈希台账
    witness_outbound_route_b.jsonl  备选路线 B（先保共同样、次日复核后放行）
"""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

from .archive import build_world
from .lab import ExternalLab, RecheckOrder, packet_for
from .run_demo import SIGNED_DOSES, eqh_map, run as run_batch_demo, target_cards
from .sealing import digest
from .witness import (
    CASE_ID,
    CABINET_ID,
    MEETING_ID,
    NORMAL_EXIT,
    AccessDenied,
    CoSignature,
    OutboundLedger,
    Principal,
    WitnessDesk,
    WitnessSample,
    co_sign,
    evaluate_retention,
    reconcile_ledger_after_handover,
    verify_exported_chain,
)

ROOT = Path(__file__).resolve().parents[1]
E01_FREEZE = "FZ-RV101-E01"
J02_FREEZE = "FZ-RV102-J02"
E01_SAMPLE = "EWS-01"
J02_SAMPLE = "JWS-02"


def display_path(path: Path) -> str:
    """仓库内路径显示为相对路径；测试临时目录则保留绝对路径。"""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _order_dict(order: RecheckOrder) -> dict[str, Any]:
    return {
        "order": order.order_id,
        "status": order.status,
        "verdict": order.verdict,
        "swatches": order.swatches,
        "doses_used_ml": order.doses_used_ml,
        "base_used_ml": order.base_used_ml,
        "requested_base_lot": order.base_lot,
        "allow_base_substitution": order.allow_base_substitution,
        "base_switch_authorization": order.base_switch_authorization,
        "authorized_base_lot": order.authorized_base_lot,
    }


def build_authorized_switch_evidence() -> dict[str, Any]:
    """单独的授权换批对照：台账必须保留 requested/charged/authorization。"""
    world = build_world()
    tubes = ["T-01", "T-02"]
    lab = ExternalLab("EXT-LAB-AUTH-SWITCH", {"A": 0.02, "B": 0.14})
    lab.receive({t: packet_for(world, t) for t in tubes},
                eqh_map(world, tubes), target_cards())
    # 原批 BL-07 只有 30mL，不够一张 50mL 色样；BL-09 是经授权的后批。
    lab.base_lots = {"BL-07": 30.0, "BL-08": 250.0, "BL-09": 250.0}
    authorization = {
        "authorization_id": "AUTH-BL07-BL09-20261208",
        "case_id": CASE_ID,
        "requested_lot": "BL-07",
        "authorized_lot": "BL-09",
        "approved_by": "生产处 P-B + 见证席 WIT-LIN-01",
        "reason": "BL-07 实物容器仅剩 30mL；授权改用同项目 BL-09，"
                  "但流水不得把 BL-09 写成 BL-07",
        "evidence_ref": "evidence/old_worktree_findings.json",
    }
    order = RecheckOrder(
        "RV-201-AUTH", "授权换批对照单（虚构）", ["A", "B"],
        SIGNED_DOSES["RV-101"], target_cards()["CARD-RV-101"], "BL-07",
        allow_base_substitution=True,
        base_switch_authorization=authorization["authorization_id"],
        authorized_base_lot="BL-09")
    lab.run_order(order, {"A": "T-01", "B": "T-02"})
    return {
        "authorization": authorization,
        "order": _order_dict(order),
        "base_ledger": lab.base_ledger,
        "base_lots_remaining": lab.base_lots,
    }


def load_old_worktree_evidence() -> dict[str, Any] | None:
    path = ROOT / "evidence" / "old_worktree_findings.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "path": str(path.relative_to(ROOT)),
        "old_worktree": data["old_worktree"],
        "commit": data["commit"],
        "contract_passes": data["contract_passes"],
        "observed_second_round_lots": data["observed_second_round_lots"],
        "bl07_remaining_at_start_of_second_pair_ml":
            data["bl07_remaining_at_start_of_second_pair_ml"],
        "first_silent_replacement": data["first_silent_replacement"],
    }


def build_principals() -> dict[str, Principal]:
    return {
        "WIT-LIN-01": Principal(
            "WIT-LIN-01", "林见（独立见证席）", "witness",
            scopes=(CASE_ID,), qualified=True, credential_id="WIT-CRED-INDEP-07"),
        "WIT-ZHOU-02": Principal(
            "WIT-ZHOU-02", "周班（交班后见证席）", "witness",
            scopes=(CASE_ID,), qualified=True, credential_id="WIT-CRED-INDEP-08"),
        "KEEPER-WC01": Principal(
            "KEEPER-WC01", "陈管（WC-01 样品保管员）", "custodian",
            scopes=(f"{CASE_ID}:custody",), credential_id="KEEPER-CRED-01"),
        "P-A": Principal(
            "P-A", "甲方有权申请人（早期存样受领人）", "party",
            scopes=(CASE_ID, f"{CASE_ID}:{E01_SAMPLE}",
                    f"{CASE_ID}:{J02_SAMPLE}"),
            credential_id="PARTY-A-ID-20261208"),
        "P-B": Principal(
            "P-B", "生产处·染料争议相对方", "party",
            scopes=(CASE_ID, f"{CASE_ID}:{J02_SAMPLE}", "production-materials"),
            credential_id="PROD-DYE-ID-01"),
        "P-X": Principal(
            "P-X", "无关第三人", "party",
            scopes=("OTHER-CASE-000",), credential_id="STRANGER-ID-9"),
    }


def build_samples(batch: dict[str, Any]) -> dict[str, WitnessSample]:
    t01 = batch["baseline_leadability"]["T-01"]
    t02 = batch["baseline_leadability"]["T-02"]
    return {
        E01_SAMPLE: WitnessSample(
            sample_id=E01_SAMPLE,
            name="RV-101 关联早期普通合格留样 E-01",
            source_tube="T-01", colorant="A", designated_lot="L-A-1",
            sealed_ml=12.0, remaining_ml=12.0, qualified=True,
            leadability=t01, cabinet_id=CABINET_ID,
            tray="TRAY-EARLY-01", location_code="WC-01/E-01",
            formula_id="FORMULA-F1-SEALED", ordinary_qualified=True,
            future_exact_lot_required=False,
            future_needs=[],
        ),
        J02_SAMPLE: WitnessSample(
            sample_id=J02_SAMPLE,
            name="RV-102 关联双方共同委托延时复验样 J-02",
            source_tube="T-02", colorant="B", designated_lot="L-B-1",
            sealed_ml=10.0, remaining_ml=10.0, qualified=True,
            leadability=t02, cabinet_id=CABINET_ID,
            tray="TRAY-JOINT-02", location_code="WC-01/J-02",
            formula_id="FORMULA-F2-SEALED", ordinary_qualified=True,
            future_exact_lot_required=True,
            future_needs=["2026-12-09 双方共签独立延时复验",
                          "RV-102 worst-case ΔE00=1.700 超差后需核对 T-02/L-B-1 原批"],
        ),
    }


def joint_signatures(principals: dict[str, Principal]) -> tuple[dict[str, Any], list[CoSignature]]:
    document = {
        "document_id": "JD-20261208-01",
        "case_id": CASE_ID,
        "meeting_id": MEETING_ID,
        "sample_id": J02_SAMPLE,
        "document": "双方共签：J-02 先作共同委托留样，次日独立延时复验",
        "minimum_retain_ml": 8.0,
        "recheck_due_at": "2026-12-09T17:00:00+08:00",
    }
    document_hash = digest(document)
    sig_a = co_sign(principals["P-A"], document["document_id"], document_hash,
                    "2026-12-08T13:35:00+08:00")
    sig_b = co_sign(principals["P-B"], document["document_id"], document_hash,
                    "2026-12-08T13:36:00+08:00")
    return document, [sig_a, sig_b]


def safe_access_check(check_name: str, fn: Any) -> dict[str, Any]:
    try:
        value = fn()
        return {"check": check_name, "allowed": True, "result": value}
    except AccessDenied as exc:
        return {"check": check_name, "allowed": False, "denied": str(exc)}


def build_sensitivity(batch: dict[str, Any]) -> dict[str, Any]:
    second = batch["second_round"]
    pair_used_total = round(
        sum(sum(order["doses_used_ml"].values()) for order in second), 6)
    rv102_used_total = round(sum(second[1]["doses_used_ml"].values()), 6)

    usage_baseline = evaluate_retention(
        sealed_ml=10.0, used_ml=pair_used_total, requested_ml=3.0,
        witness_qualified=True, co_signed=True, minimum_retain_ml=4.0)
    usage_variant = evaluate_retention(
        sealed_ml=10.0, used_ml=rv102_used_total, requested_ml=3.0,
        witness_qualified=True, co_signed=True, minimum_retain_ml=4.0)
    qualification_baseline = evaluate_retention(
        sealed_ml=10.0, used_ml=pair_used_total, requested_ml=2.0,
        witness_qualified=True, co_signed=True, minimum_retain_ml=4.0)
    qualification_variant = evaluate_retention(
        sealed_ml=10.0, used_ml=pair_used_total, requested_ml=2.0,
        witness_qualified=False, co_signed=True, minimum_retain_ml=4.0)
    return {
        "same_case": "SENS-CASE-20261208",
        "fixed_facts": {
            "sealed_ml": 10.0,
            "meeting_minimum_retain_ml": 4.0,
            "requested_ml": {"usage_comparison": 3.0,
                             "qualification_comparison": 2.0},
        },
        "usage_only_change": {
            "changed_variable": "production_used_ml",
            "why_real": "基线用本轮 RV-101+RV-102 真实分液器耗量合计；"
                        "对照只改计入本案的生产用量为 RV-102 一单真实耗量",
            "baseline_used_ml": pair_used_total,
            "variant_used_ml": rv102_used_total,
            "baseline": usage_baseline,
            "variant": usage_variant,
            "retained_delta_ml": round(usage_variant["retained_ml"]
                                       - usage_baseline["retained_ml"], 6),
            "released_delta_ml": round(usage_variant["released_ml"]
                                       - usage_baseline["released_ml"], 6),
        },
        "qualification_only_change": {
            "changed_variable": "witness_qualified",
            "why_real": "生产用量、封管体积、申请量和共签均不变，仅见证资格失效",
            "baseline": qualification_baseline,
            "variant": qualification_variant,
            "retained_delta_ml": round(qualification_variant["retained_ml"]
                                       - qualification_baseline["retained_ml"], 6),
            "released_delta_ml": round(qualification_variant["released_ml"]
                                       - qualification_baseline["released_ml"], 6),
        },
    }


def build_route_a(out_dir: Path, principals: dict[str, Principal],
                  batch: dict[str, Any], auth_evidence: dict[str, Any],
                  old_evidence: dict[str, Any] | None) -> dict[str, Any]:
    ledger_path = out_dir / "witness_outbound.jsonl"
    if ledger_path.exists():
        ledger_path.unlink()
    ledger = OutboundLedger(ledger_path)
    desk = WitnessDesk(ledger=ledger, route="separate_scopes")
    for principal in principals.values():
        desk.add_principal(principal)
    samples = build_samples(batch)
    for sample in samples.values():
        desk.add_sample(sample)

    counts = [
        desk.confirm_physical_count(E01_SAMPLE, 12.0, "KEEPER-WC01",
                                    "2026-12-08T13:25:00+08:00"),
        desk.confirm_physical_count(J02_SAMPLE, 10.0, "KEEPER-WC01",
                                    "2026-12-08T13:26:00+08:00"),
    ]
    joint_document, signatures = joint_signatures(principals)
    entrustment = desk.create_joint_entrustment(
        entrustment_id="JD-20261208-01", case_id=CASE_ID,
        document_id=joint_document["document_id"], sample_id=J02_SAMPLE,
        signatures=signatures, minimum_retain_ml=8.0,
        recheck_due_at=joint_document["recheck_due_at"],
        at="2026-12-08T13:36:00+08:00")

    desk.freeze_sample(
        freeze_id=E01_FREEZE, case_id=CASE_ID, sample_id=E01_SAMPLE,
        legal_basis_id="LB-E01-AUTHORIZED-COLLECTION",
        basis_kind="authorized_collection",
        basis_text="有权方 P-A 凭早期存样领用文书、身份凭据和普通合格留样核验，"
                   "可在会前经正常出口领取 E-01；该样无后续指定原批使用需求。",
        principal_ids=["P-A"], witness_id="WIT-LIN-01",
        minimum_retain_ml=0.0, retain_until="2026-12-08T14:30:00+08:00",
        created_at="2026-12-08T09:05:00+08:00")
    desk.freeze_sample(
        freeze_id=J02_FREEZE, case_id=CASE_ID, sample_id=J02_SAMPLE,
        legal_basis_id="LB-J02-JOINT-DELAYED-RECHECK",
        basis_kind="joint_co_sign_release",
        basis_text="P-A 与生产处 P-B 双方共签，J-02 作为共同委托最低 8mL 留样，"
                   "次日独立延时复验；RV-102 争议仍需 T-02/L-B-1 指定原批。",
        principal_ids=["P-A", "P-B"], witness_id="WIT-LIN-01",
        minimum_retain_ml=8.0, retain_until="2026-12-09T18:00:00+08:00",
        created_at="2026-12-08T13:36:00+08:00")

    production_package = {
        "case_id": CASE_ID,
        "submitted_by": "P-B 生产处",
        "submitted_at": "2026-12-08T13:20:00+08:00",
        "inventory_rule": "只从试色真实用量、授权换批和实物盘点/台账提交；"
                          "不从最初订单凭空估库存",
        "real_trial_usage_second_round": batch["second_round"],
        "same_batch_arrangement": batch.get("same_batch_arrangement"),
        "corrected_base_ledger": batch["base_ledger"],
        "physical_base_remaining_after_corrected_run": batch["base_lots_remaining"],
        "shortage_cutoff_record": batch["shortage_case"],
        "old_point_worktree_evidence": old_evidence,
        "authorized_batch_switch_control": auth_evidence,
        "witness_physical_counts": counts,
    }
    package_hash = digest(production_package)
    desk.audit.add({"kind": "production-materials-submitted",
                   "package_hash": package_hash,
                   "material_keys": list(production_package.keys())})

    access_checks = [
        safe_access_check("custodian_queries_own_freeze_basis_E01", lambda: {
            "access_reason": desk.get_freeze_basis("KEEPER-WC01", E01_FREEZE)["access_reason"],
            "location_visible": desk.get_freeze_basis("KEEPER-WC01", E01_FREEZE)["sample"]["location_code"],
        }),
        safe_access_check("party_B_queries_joint_freeze_basis_redacted", lambda: {
            "access_reason": desk.get_freeze_basis("P-B", J02_FREEZE)["access_reason"],
            "sample": desk.get_freeze_basis("P-B", J02_FREEZE)["sample"],
        }),
        safe_access_check("party_A_cannot_query_E01_location", lambda:
                          desk.query_sample_resource("P-A", E01_SAMPLE, "storage_location")),
        safe_access_check("party_B_cannot_query_J02_formula", lambda:
                          desk.query_sample_resource("P-B", J02_SAMPLE, "formula")),
        safe_access_check("outsider_cannot_query_J02_basis", lambda:
                          desk.get_freeze_basis("P-X", J02_FREEZE)),
    ]

    release = desk.release_sample(
        witness_id="WIT-LIN-01", freeze_id=E01_FREEZE, recipient_id="P-A",
        volume_ml=12.0, at="2026-12-08T13:42:00+08:00",
        note="路线A：先确证 E-01=12mL 与 J-02=10mL 已在唯一见证柜内分托盘隔离；"
             "按 E-01 各自范围全额实释，P-A 经 EXIT-NORMAL-01 领取")

    conflict = desk.record_conflict_decision(
        decision_id="CD-20261208-01", meeting_id=MEETING_ID,
        witness_id="WIT-LIN-01",
        served=[{"request": "P-A 会前领用 RV-101 关联早期存样 E-01",
                "outbound_id": release["receipt"]["outbound_id"],
                "volume_ml": 12.0, "exit_id": NORMAL_EXIT}],
        deferred=[{"request": "双方共签的 RV-102/J-02 当日独立延时复验",
                  "freeze_id": J02_FREEZE, "sample_id": J02_SAMPLE,
                  "reason": "共签完成于会前 24 分钟，独立比色/复核台无法在 14:00 会期内完成；"
                            "J-02 含指定 L-B-1 原批最低 8mL，不得用近似预测色取消"}],
        retain_until="2026-12-09T18:00:00+08:00",
        at="2026-12-08T13:45:00+08:00",
        rationale="唯一独立见证柜可分隔实物但不能同时压缩会期；"
                  "本次只放行范围清楚、普通合格且无后续原批需求的 E-01；"
                  "J-02 今日不再向任何第三方放行，保留至次日 18:00")

    handover = desk.shift_handover(
        from_witness_id="WIT-LIN-01", to_witness_id="WIT-ZHOU-02",
        at="2026-12-08T16:30:00+08:00")
    reconciliation = reconcile_ledger_after_handover(
        ledger_path, freeze_id=E01_FREEZE, sample_id=E01_SAMPLE)

    audit_path = out_dir / "witness_audit_chain.json"
    audit_verification = desk.audit_verification()
    audit_path.write_text(json.dumps({
        "chain_name": "witness-audit",
        "verification": audit_verification,
        "envelopes": desk.audit.export(),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    audit_path.chmod(0o644)
    audit_reload = verify_exported_chain(audit_path)

    handover_report_path = out_dir / "witness_handover_report.json"
    handover_report_path.write_text(json.dumps({
        "handover": handover,
        "outbound_reconciliation": reconciliation,
        "audit_reload": audit_reload,
    }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    handover_report_path.chmod(0o644)

    return {
        "route": "separate_scopes",
        "selected_for_demo": True,
        "cabinet": desk.cabinet,
        "principals": {pid: asdict_safe(p) for pid, p in principals.items()},
        "physical_counts": counts,
        "joint_document": joint_document,
        "joint_entrustment": {
            "entrustment_id": entrustment.entrustment_id,
            "minimum_retain_ml": entrustment.minimum_retain_ml,
            "recheck_due_at": entrustment.recheck_due_at,
            "signers": [s.signer_id for s in entrustment.signatures],
            "signatures": [s.__dict__ for s in entrustment.signatures],
        },
        "freezes": {fid: f.__dict__ for fid, f in desk.freezes.items()},
        "access_checks": access_checks,
        "production_package_hash": package_hash,
        "production_package": production_package,
        "real_release": release,
        "conflict_decision": conflict,
        "shift_handover": handover,
        "post_handover_ledger_reconciliation": reconciliation,
        "audit_verification": audit_verification,
        "audit_chain_reload": audit_reload,
        "audit_chain_file": display_path(audit_path),
        "handover_report_file": display_path(handover_report_path),
        "ledger_file": display_path(ledger_path),
    }


def asdict_safe(obj: Any) -> dict[str, Any]:
    from dataclasses import asdict
    return asdict(obj)


def build_route_b(out_dir: Path, principals: dict[str, Principal],
                  batch: dict[str, Any]) -> dict[str, Any]:
    """备选路线：先保住共同委托 J-02，次日独立复核后再放行普通合格 E-01。"""
    ledger_path = out_dir / "witness_outbound_route_b.jsonl"
    if ledger_path.exists():
        ledger_path.unlink()
    ledger = OutboundLedger(ledger_path)
    desk = WitnessDesk(ledger=ledger, route="preserve_joint_then_next_day")
    for principal in principals.values():
        desk.add_principal(principal)
    samples = build_samples(batch)
    for sample in samples.values():
        desk.add_sample(sample)
    desk.confirm_physical_count(E01_SAMPLE, 12.0, "KEEPER-WC01",
                                 "2026-12-08T13:25:00+08:00")
    desk.confirm_physical_count(J02_SAMPLE, 10.0, "KEEPER-WC01",
                                 "2026-12-08T13:26:00+08:00")
    _, signatures = joint_signatures(principals)
    desk.create_joint_entrustment(
        entrustment_id="JD-20261208-01-B", case_id=CASE_ID,
        document_id="JD-20261208-01", sample_id=J02_SAMPLE,
        signatures=signatures, minimum_retain_ml=8.0,
        recheck_due_at="2026-12-09T17:00:00+08:00",
        at="2026-12-08T13:36:00+08:00")
    desk.freeze_sample(
        freeze_id=E01_FREEZE + "-B", case_id=CASE_ID, sample_id=E01_SAMPLE,
        legal_basis_id="LB-E01-AUTHORIZED-COLLECTION-B",
        basis_kind="authorized_collection",
        basis_text="路线B：会前先保共同样，E-01 领用顺延至次日复核后办理。",
        principal_ids=["P-A"], witness_id="WIT-LIN-01",
        minimum_retain_ml=0.0, retain_until="2026-12-09T11:00:00+08:00",
        created_at="2026-12-08T09:05:00+08:00")
    desk.freeze_sample(
        freeze_id=J02_FREEZE + "-B", case_id=CASE_ID, sample_id=J02_SAMPLE,
        legal_basis_id="LB-J02-JOINT-DELAYED-RECHECK-B",
        basis_kind="joint_co_sign_release",
        basis_text="路线B：J-02 优先封入唯一见证柜共同托盘，今日不办独立复核。",
        principal_ids=["P-A", "P-B"], witness_id="WIT-LIN-01",
        minimum_retain_ml=8.0, retain_until="2026-12-09T18:00:00+08:00",
        created_at="2026-12-08T13:36:00+08:00")
    conflict = desk.record_conflict_decision(
        decision_id="CD-20261208-02-B", meeting_id=MEETING_ID,
        witness_id="WIT-LIN-01",
        served=[{"request": "共同委托 J-02 获得优先封存与最低 8mL 保留",
                "freeze_id": J02_FREEZE + "-B"}],
        deferred=[{"request": "P-A 领用 E-01", "freeze_id": E01_FREEZE + "-B",
                   "wait_until": "2026-12-09T11:00:00+08:00"}],
        retain_until="2026-12-09T18:00:00+08:00",
        at="2026-12-08T14:00:00+08:00",
        rationale="会期与唯一见证柜冲突时，证人选择先保住双方共同委托样本；"
                  "E-01 今日不可再给，顺延一天，而非用近似色取消 J-02 冻结")
    next_day_recheck = {
        "scheduled_at": "2026-12-09T10:00:00+08:00",
        "sample_id": J02_SAMPLE,
        "scope": "双方共签延时独立复验，核对 T-02/L-B-1 指定原批",
        "status": "planned_in_fictional_demo",
    }
    release = desk.release_sample(
        witness_id="WIT-LIN-01", freeze_id=E01_FREEZE + "-B",
        recipient_id="P-A", volume_ml=12.0,
        at="2026-12-09T11:05:00+08:00",
        note="次日共同样保全与独立复核安排落实后，E-01 经正常出口合法释放")
    reconciliation = reconcile_ledger_after_handover(ledger_path, freeze_id=E01_FREEZE + "-B")
    return {
        "route": "preserve_joint_then_next_day",
        "selected_for_demo": False,
        "conflict_decision": conflict,
        "next_day_recheck": next_day_recheck,
        "real_release": release,
        "ledger_reconciliation": reconciliation,
        "ledger_file": display_path(ledger_path),
    }


def run(out_dir: str | Path | None = None) -> dict[str, Any]:
    out_dir = Path(out_dir) if out_dir is not None else ROOT
    out_dir.mkdir(parents=True, exist_ok=True)

    # 复用旧复验台的真实颜色/耗量链；其 run() 会刷新 demo_result.json。
    with contextlib.redirect_stdout(io.StringIO()):
        batch = run_batch_demo()

    principals = build_principals()
    auth_evidence = build_authorized_switch_evidence()
    old_evidence = load_old_worktree_evidence()
    sensitivity = build_sensitivity(batch)
    route_a = build_route_a(out_dir, principals, batch, auth_evidence, old_evidence)
    route_b = build_route_b(out_dir, principals, batch)

    main_release = route_a["real_release"]["receipt"]
    result = {
        "task": "合成色卡两份分液承诺的同批检验与见证人留样冻结释放（虚构离线演示）",
        "generated_at_scenario": "2026-12-08T16:30:00+08:00",
        "case_id": CASE_ID,
        "meeting_id": MEETING_ID,
        "cabinet_id": CABINET_ID,
        "answer": {
            "question": "见证人开会前能真正解除哪一笔留样冻结？",
            "released_freeze_id": E01_FREEZE,
            "released_sample_id": E01_SAMPLE,
            "related_dispensing_commitment": "RV-101",
            "outbound_id": main_release["outbound_id"],
            "recipient_id": main_release["recipient_id"],
            "recipient_name": main_release["recipient_name"],
            "released_ml": main_release["volume_ml"],
            "exit_id": main_release["exit_id"],
            "outbound_chain_hash": route_a["real_release"]["outbound_envelope_hash"],
            "still_frozen_freeze_id": J02_FREEZE,
            "still_frozen_sample_id": J02_SAMPLE,
            "retained_minimum_ml": 8.0,
            "decision": "会前只实解 RV-101 关联的普通合格早期存样 FZ-RV101-E01；"
                        "RV-102 关联的双方共同委托 J-02 因次日仍需 T-02/L-B-1 指定原批，"
                        "不得用预测近似色取消冻结，继续保留至 2026-12-09T18:00。",
        },
        "batch_commitment_summary": {
            "contract_script": "known_issues/shared_base.py",
            "old_point_worktree": ".worktrees/old-point @ bd8b5da",
            "old_contract_passes": False,
            "corrected_second_round_lots": sorted({
                s["base_lot"] for o in batch["second_round"] for s in o["swatches"]}),
            "corrected_contract_expected_lots": ["BL-07"],
            "shortage_cutoff_order": batch["shortage_case"]["orders"][1]["order"],
            "shortage_cutoff_status": batch["shortage_case"]["orders"][1]["status"],
        },
        "sensitivity": sensitivity,
        "route_a_separate_scopes": route_a,
        "route_b_preserve_then_next_day": route_b,
        "artifacts": {
            "witness_result": str((out_dir / "witness_result.json").name),
            "route_a_outbound_jsonl": route_a["ledger_file"],
            "route_a_audit_chain_json": route_a["audit_chain_file"],
            "route_a_handover_report_json": route_a["handover_report_file"],
            "route_b_outbound_jsonl": route_b["ledger_file"],
            "old_worktree_evidence": "evidence/old_worktree_findings.json",
            "batch_result": "demo_result.json",
        },
    }
    output_path = out_dir / "witness_result.json"
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2,
                                      default=str), encoding="utf-8")
    return result


def main() -> int:
    result = run()
    answer = result["answer"]
    print("=" * 78)
    print("留样见证演示结论")
    print("=" * 78)
    print(f"可实解冻结：{answer['released_freeze_id']} / {answer['released_sample_id']}"
          f"（关联 {answer['related_dispensing_commitment']}）")
    print(f"真实出库：{answer['outbound_id']} -> {answer['recipient_name']} "
          f"{answer['released_ml']:g}mL，出口 {answer['exit_id']}")
    print(f"出库哈希：{answer['outbound_chain_hash']}")
    print(f"仍冻结：{answer['still_frozen_freeze_id']} / "
          f"{answer['still_frozen_sample_id']}，最低保留 8mL 至 2026-12-09 18:00")
    print(f"结果文件：{ROOT / 'witness_result.json'}")
    print("交班查回：python3 -m dye_archive.witness_handover")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
