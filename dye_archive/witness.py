"""双方可分别核对的留样见证、合法冻结与正常出库台账。

本模块是离线虚构演示：所有当事人、文书、柜号和出库记录均为模拟数据。
它把三类边界做成可执行规则：

1. 见证席只按实物剩量、开会最低留样量、共同委托人共签身份和合法冻结行事；
2. 出库必须走正常出口并写入追加式哈希台账，交班后的新见证人可独立重链查回；
3. 当事人只能查询委托范围内的冻结依据，不能越权读取配方和保管位置；
   样品保管员可查自己柜管冻结依据，见证席持有完整处置链。

预测近似色不能替代某管指定原批的后续使用需求；因此带 ``future_exact_lot_required``
的共同复验样只能保留最低量，不能因色卡近似而整笔解冻。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .sealing import GENESIS, Chain, digest, verify_envelope

CASE_ID = "CASE-DYE-2026-1208-WITNESS"
MEETING_ID = "MEET-2026-1208-1400"
CABINET_ID = "WC-01"
NORMAL_EXIT = "EXIT-NORMAL-01"
DEFAULT_AT = "2026-12-08T13:40:00+08:00"


class WitnessError(RuntimeError):
    """见证流程的基础错误。"""


class AccessDenied(WitnessError):
    """查询或处置超出委托/岗位范围。"""


class PhysicalCountMismatch(WitnessError):
    """实物盘点与台账剩量不一致。"""


class ReleaseRuleError(WitnessError):
    """不满足合法释放、最低留样或正常出口条件。"""


@dataclass(frozen=True)
class Principal:
    """一个人/机构在见证案中的身份与委托边界。"""

    principal_id: str
    name: str
    role: str  # witness / custodian / party / production / recipient
    scopes: tuple[str, ...] = ()
    qualified: bool = True
    credential_id: str = ""
    can_read_formula: bool = False
    can_read_location: bool = False


@dataclass(frozen=True)
class CoSignature:
    signer_id: str
    document_id: str
    document_hash: str
    signature: str
    signed_at: str


@dataclass
class JointEntrustment:
    entrustment_id: str
    case_id: str
    document_id: str
    sample_id: str
    minimum_retain_ml: float
    recheck_due_at: str
    signatures: list[CoSignature] = field(default_factory=list)
    status: str = "active"


@dataclass
class WitnessSample:
    sample_id: str
    name: str
    source_tube: str
    colorant: str
    designated_lot: str
    sealed_ml: float
    remaining_ml: float
    qualified: bool
    leadability: dict[str, Any]
    cabinet_id: str
    tray: str
    location_code: str
    formula_id: str
    ordinary_qualified: bool = True
    future_exact_lot_required: bool = False
    future_needs: list[str] = field(default_factory=list)
    count_confirmed: bool = False
    counted_remaining_ml: float | None = None

    def public_snapshot(self, principal: Principal) -> dict[str, Any]:
        """按查询人边界裁剪样管信息；当事人默认看不到配方与具体位置。"""
        data = asdict(self)
        show_operational_location = (
            principal.role in {"witness", "custodian"}
            or (principal.can_read_location
                and f"location:{self.cabinet_id}" in principal.scopes)
        )
        show_formula = principal.role == "witness" or principal.can_read_formula
        if not show_operational_location:
            data["cabinet_id"] = None
            data["tray"] = None
            data["location_code"] = None
        if not show_formula:
            data["formula_id"] = None
        return data


@dataclass
class Freeze:
    freeze_id: str
    case_id: str
    sample_id: str
    legal_basis_id: str
    basis_kind: str
    basis_text: str
    principal_ids: list[str]
    witness_id: str
    custodian_id: str
    created_at: str
    meeting_id: str
    minimum_retain_ml: float
    retain_until: str
    status: str = "frozen"  # frozen / partially_released / released
    released_ml: float = 0.0
    outbound_ids: list[str] = field(default_factory=list)
    released_at: str | None = None


@dataclass
class OutboundReceipt:
    outbound_id: str
    route: str
    freeze_id: str
    case_id: str
    sample_id: str
    source_tube: str
    designated_lot: str
    recipient_id: str
    recipient_name: str
    volume_ml: float
    exit_id: str
    exit_kind: str
    witness_id: str
    custodian_id: str
    released_at: str
    note: str


class OutboundLedger:
    """只追加的真实出库哈希台账；可落 JSONL，交班后可重新载入核验。"""

    def __init__(self, path: str | Path | None = None):
        self.chain = Chain("witness-outbound")
        self.path = Path(path) if path is not None else None

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        env = self.chain.add(record)
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(env, ensure_ascii=False,
                                    separators=(",", ":")) + "\n")
        return env

    def verify(self) -> tuple[bool, str]:
        ok, message, _env = self.chain.verify_chain()
        return ok, message

    @property
    def records(self) -> list[dict[str, Any]]:
        return [env["body"]["record"] for env in self.chain.envelopes]

    def find(self, **filters: Any) -> list[dict[str, Any]]:
        out = []
        for record in self.records:
            if all(record.get(key) == value for key, value in filters.items()):
                out.append(record)
        return out

    def save_jsonl(self, path: str | Path) -> None:
        path = Path(path)
        with path.open("w", encoding="utf-8") as fh:
            for env in self.chain.envelopes:
                fh.write(json.dumps(env, ensure_ascii=False) + "\n")

    @classmethod
    def load_jsonl(cls, path: str | Path) -> "OutboundLedger":
        ledger = cls(path)
        envs: list[dict[str, Any]] = []
        with Path(path).open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    envs.append(json.loads(line))
        ledger.chain.envelopes = envs
        if envs:
            ledger.chain.tip = envs[-1]["hash"]
        return ledger


def co_sign(principal: Principal, document_id: str, document_hash: str,
            signed_at: str = DEFAULT_AT) -> CoSignature:
    """生成模拟共签；签名覆盖签署人凭据与文书哈希。"""
    signature_material = {
        "signer_id": principal.principal_id,
        "credential_id": principal.credential_id,
        "document_id": document_id,
        "document_hash": document_hash,
    }
    return CoSignature(
        signer_id=principal.principal_id,
        document_id=document_id,
        document_hash=document_hash,
        signature="SIG-" + digest(signature_material)[:32],
        signed_at=signed_at,
    )


def verify_co_signature(signature: CoSignature,
                        principal: Principal) -> tuple[bool, str]:
    if signature.signer_id != principal.principal_id:
        return False, "签署人与身份凭据不符"
    if not principal.qualified:
        return False, "签署人见证/委托资格无效"
    expected = "SIG-" + digest({
        "signer_id": principal.principal_id,
        "credential_id": principal.credential_id,
        "document_id": signature.document_id,
        "document_hash": signature.document_hash,
    })[:32]
    if not _constant_equal(expected, signature.signature):
        return False, "共签哈希不符"
    return True, "ok"


def _constant_equal(a: str, b: str) -> bool:
    if len(a) != len(b):
        return False
    result = 0
    for x, y in zip(a, b):
        result |= ord(x) ^ ord(y)
    return result == 0


def evaluate_retention(*, sealed_ml: float, used_ml: float, requested_ml: float,
                       witness_qualified: bool, co_signed: bool,
                       minimum_retain_ml: float = 4.0,
                       exact_lot_future_required: bool = True) -> dict[str, Any]:
    """同一案单变量留样差异计算器。

    生产用量改变实物剩量；见证资格/共签改变处置合法性与最低保留约束。
    所有体积均以实物封管/台账余额为输入，不按最初订单公式估算。
    """
    physical_remaining = round(sealed_ml - used_ml, 6)
    if physical_remaining < -1e-9:
        raise ReleaseRuleError("生产已用量超过封管体积，实物账不平")
    if not witness_qualified or not co_signed:
        missing = []
        if not witness_qualified:
            missing.append("独立见证资格无效")
        if not co_signed:
            missing.append("缺少双方共签")
        return {
            "lawful_release": False,
            "released_ml": 0.0,
            "retained_ml": physical_remaining,
            "physical_remaining_ml": physical_remaining,
            "minimum_retain_ml": minimum_retain_ml,
            "releasable_above_minimum_ml": 0.0,
            "reason": "；".join(missing) + "：冻结不得解除，全部实物继续留存",
            "exact_lot_protected": exact_lot_future_required,
        }
    releasable = max(0.0, physical_remaining - minimum_retain_ml)
    released = round(min(requested_ml, releasable), 6)
    retained = round(physical_remaining - released, 6)
    if released < requested_ml - 1e-9:
        reason = (f"申请领用 {requested_ml:g}mL，但会议最低留样 {minimum_retain_ml:g}mL "
                  f"后仅可放行 {releasable:g}mL；按可放行上限真实出库")
    else:
        reason = f"资格与共签齐备，保留会议最低量 {minimum_retain_ml:g}mL 后按申请放行"
    return {
        "lawful_release": True,
        "released_ml": released,
        "retained_ml": retained,
        "physical_remaining_ml": physical_remaining,
        "minimum_retain_ml": minimum_retain_ml,
        "releasable_above_minimum_ml": round(releasable, 6),
        "reason": reason,
        "exact_lot_protected": exact_lot_future_required,
    }


class WitnessDesk:
    """一个独立见证柜前的见证席：身份、冻结、盘点、放行与交班。"""

    def __init__(self, *, cabinet_id: str = CABINET_ID,
                 custodian_id: str = "KEEPER-WC01",
                 witness_id: str = "WIT-LIN-01",
                 ledger: OutboundLedger | None = None,
                 route: str = "separate_scopes"):
        self.cabinet = {"cabinet_id": cabinet_id, "independent_witness_cabinet": True,
                        "trays": {}}
        self.custodian_id = custodian_id
        self.witness_id = witness_id
        self.route = route
        self.principals: dict[str, Principal] = {}
        self.samples: dict[str, WitnessSample] = {}
        self.freezes: dict[str, Freeze] = {}
        self.entrustments: dict[str, JointEntrustment] = {}
        self.conflict_decisions: dict[str, dict[str, Any]] = {}
        self.audit = Chain("witness-audit")
        self.ledger = ledger or OutboundLedger()
        self.handover_reports: list[dict[str, Any]] = []
        self._outbound_seq = 0

    def add_principal(self, principal: Principal) -> None:
        self.principals[principal.principal_id] = principal
        self.audit.add({"kind": "principal-registered", "principal": asdict(principal)})

    def add_sample(self, sample: WitnessSample) -> None:
        self.samples[sample.sample_id] = sample
        self.cabinet["trays"].setdefault(sample.tray, []).append(sample.sample_id)
        self.audit.add({"kind": "sample-registered", "sample_id": sample.sample_id,
                        "source_tube": sample.source_tube,
                        "designated_lot": sample.designated_lot,
                        "sealed_ml": sample.sealed_ml, "cabinet": self.cabinet["cabinet_id"]})

    def confirm_physical_count(self, sample_id: str, counted_ml: float,
                                counter_id: str, at: str = DEFAULT_AT) -> dict[str, Any]:
        sample = self.samples[sample_id]
        if abs(counted_ml - sample.remaining_ml) > 1e-6:
            raise PhysicalCountMismatch(
                f"{sample_id} 盘点 {counted_ml:g}mL 与台账 {sample.remaining_ml:g}mL 不符")
        sample.count_confirmed = True
        sample.counted_remaining_ml = counted_ml
        event = self.audit.add({
            "kind": "physical-count-confirmed", "at": at,
            "sample_id": sample_id, "counted_ml": counted_ml,
            "counter_id": counter_id,
        })
        return {"sample_id": sample_id, "counted_ml": counted_ml,
                "counter_id": counter_id, "audit_hash": event["hash"]}

    def create_joint_entrustment(self, *, entrustment_id: str, case_id: str,
                                 document_id: str, sample_id: str,
                                 signatures: list[CoSignature],
                                 minimum_retain_ml: float,
                                 recheck_due_at: str,
                                 at: str = DEFAULT_AT) -> JointEntrustment:
        if sample_id not in self.samples:
            raise WitnessError(f"共同委托样管不存在：{sample_id}")
        if len({s.signer_id for s in signatures}) < 2:
            raise WitnessError("延时复验须至少双方共签")
        for sig in signatures:
            principal = self.principals.get(sig.signer_id)
            if principal is None:
                raise AccessDenied(f"共签人未登记：{sig.signer_id}")
            ok, why = verify_co_signature(sig, principal)
            if not ok:
                raise AccessDenied(f"共签无效 {sig.signer_id}：{why}")
        sample = self.samples[sample_id]
        if minimum_retain_ml > sample.remaining_ml + 1e-9:
            raise ReleaseRuleError("会议最低留样量超过实际剩量")
        entrustment = JointEntrustment(
            entrustment_id=entrustment_id, case_id=case_id,
            document_id=document_id, sample_id=sample_id,
            minimum_retain_ml=minimum_retain_ml,
            recheck_due_at=recheck_due_at, signatures=list(signatures))
        self.entrustments[entrustment_id] = entrustment
        self.audit.add({"kind": "joint-entrustment-created", "at": at,
                        "entrustment_id": entrustment_id,
                        "signers": [s.signer_id for s in signatures],
                        "minimum_retain_ml": minimum_retain_ml,
                        "recheck_due_at": recheck_due_at})
        return entrustment

    def freeze_sample(self, *, freeze_id: str, case_id: str, sample_id: str,
                      legal_basis_id: str, basis_kind: str, basis_text: str,
                      principal_ids: list[str], witness_id: str,
                      minimum_retain_ml: float, retain_until: str,
                      created_at: str = DEFAULT_AT,
                      meeting_id: str = MEETING_ID,
                      custodian_id: str | None = None) -> Freeze:
        sample = self.samples[sample_id]
        witness = self.principals.get(witness_id)
        if witness is None or witness.role != "witness" or not witness.qualified:
            raise AccessDenied("只有具备独立资格的见证席可设立合法冻结")
        for pid in principal_ids:
            if pid not in self.principals:
                raise AccessDenied(f"冻结当事人未登记：{pid}")
        if not sample.count_confirmed:
            raise PhysicalCountMismatch("未完成实物盘点确认，不得设立见证冻结")
        if minimum_retain_ml > sample.remaining_ml + 1e-9:
            raise ReleaseRuleError("最低留样量超过实物剩量")
        if any(f.sample_id == sample_id and f.status != "released"
               for f in self.freezes.values()):
            raise WitnessError(f"{sample_id} 已有有效冻结，不得重复设立")
        freeze = Freeze(
            freeze_id=freeze_id, case_id=case_id, sample_id=sample_id,
            legal_basis_id=legal_basis_id, basis_kind=basis_kind,
            basis_text=basis_text, principal_ids=list(principal_ids),
            witness_id=witness_id,
            custodian_id=custodian_id or self.custodian_id,
            created_at=created_at, meeting_id=meeting_id,
            minimum_retain_ml=minimum_retain_ml, retain_until=retain_until)
        self.freezes[freeze_id] = freeze
        self.audit.add({
            "kind": "freeze-created", "at": created_at, "freeze_id": freeze_id,
            "sample_id": sample_id, "legal_basis_id": legal_basis_id,
            "basis_hash": digest({"legal_basis_id": legal_basis_id,
                                  "basis_text": basis_text}),
            "minimum_retain_ml": minimum_retain_ml, "retain_until": retain_until,
            "principal_ids": principal_ids, "witness_id": witness_id,
        })
        return freeze

    def _principal(self, requester_id: str) -> Principal:
        principal = self.principals.get(requester_id)
        if principal is None:
            raise AccessDenied(f"未登记主体：{requester_id}")
        return principal

    def can_view_freeze_basis(self, requester_id: str,
                               freeze_id: str) -> tuple[bool, str]:
        principal = self._principal(requester_id)
        freeze = self.freezes.get(freeze_id)
        if freeze is None:
            raise WitnessError(f"冻结不存在：{freeze_id}")
        if principal.role == "witness" and principal.qualified \
                and principal.principal_id == freeze.witness_id:
            return True, "case_witness"
        if principal.role == "custodian" \
                and principal.principal_id == freeze.custodian_id:
            return True, "assigned_custodian_freeze_basis"
        if principal.role == "party" and principal.principal_id in freeze.principal_ids \
                and freeze.case_id in principal.scopes:
            return True, "delegated_party_case_scope"
        if principal.role == "recipient" and any(
                r["recipient_id"] == principal.principal_id
                for r in self.ledger.find(freeze_id=freeze_id)):
            return True, "recipient_own_outbound_receipt"
        return False, "outside_委托范围或非本冻结岗位"

    def get_freeze_basis(self, requester_id: str, freeze_id: str) -> dict[str, Any]:
        allowed, reason = self.can_view_freeze_basis(requester_id, freeze_id)
        if not allowed:
            raise AccessDenied(f"{requester_id} 无权查询 {freeze_id}：{reason}")
        freeze = self.freezes[freeze_id]
        sample = self.samples[freeze.sample_id]
        principal = self.principals[requester_id]
        return {
            "access_reason": reason,
            "freeze": asdict(freeze),
            "sample": sample.public_snapshot(principal),
            "audit_tip": self.audit.tip,
        }

    def query_sample_resource(self, requester_id: str, sample_id: str,
                              resource: str) -> dict[str, Any]:
        """查询配方或保管位置；越权直接拒绝，不返回裁剪后的敏感值。"""
        principal = self._principal(requester_id)
        sample = self.samples[sample_id]
        freeze = next((f for f in self.freezes.values() if f.sample_id == sample_id), None)
        if resource == "formula":
            allowed = principal.role == "witness" or principal.can_read_formula
            if not allowed:
                raise AccessDenied(
                    f"{requester_id} 超出委托范围，不得查询 {sample_id} 的配方")
            return {"sample_id": sample_id, "formula_id": sample.formula_id,
                    "note": "配方密封件仅向见证席/授权配方主体开放"}
        if resource == "storage_location":
            allowed = principal.role in {"witness", "custodian"} or (
                principal.can_read_location
                and f"location:{sample.cabinet_id}" in principal.scopes)
            if not allowed:
                raise AccessDenied(
                    f"{requester_id} 超出委托范围，不得查询 {sample_id} 的保管位置")
            return {"sample_id": sample_id, "cabinet_id": sample.cabinet_id,
                    "tray": sample.tray, "location_code": sample.location_code}
        if resource == "freeze_basis":
            if freeze is None:
                raise WitnessError(f"{sample_id} 无冻结依据")
            return self.get_freeze_basis(requester_id, freeze.freeze_id)
        raise WitnessError(f"未知资源：{resource}")

    def release_sample(self, *, witness_id: str, freeze_id: str,
                       recipient_id: str, volume_ml: float | None = None,
                       exit_id: str = NORMAL_EXIT, route: str | None = None,
                       at: str = DEFAULT_AT, note: str = "") -> dict[str, Any]:
        witness = self._principal(witness_id)
        if witness.role != "witness" or not witness.qualified:
            raise AccessDenied("只有合格见证席可以执行实释")
        freeze = self.freezes.get(freeze_id)
        if freeze is None:
            raise WitnessError(f"冻结不存在：{freeze_id}")
        if witness.principal_id != freeze.witness_id:
            raise AccessDenied("非本冻结承办见证席")
        if freeze.status == "released":
            raise ReleaseRuleError(f"{freeze_id} 已全额释放，不得重复出库")
        recipient = self._principal(recipient_id)
        if recipient.role not in {"party", "recipient"}:
            raise AccessDenied("受领人必须是有权方或登记受领人")
        if recipient.principal_id not in freeze.principal_ids and recipient.role != "recipient":
            raise AccessDenied("受领人不在该冻结的共同/授权主体范围内")
        if freeze.basis_kind not in {
                "authorized_collection", "joint_co_sign_release", "court_order",
                "administrative_release"}:
            raise ReleaseRuleError(f"合法依据类型不支持正常出口：{freeze.basis_kind}")
        sample = self.samples[freeze.sample_id]
        if not sample.qualified or not sample.ordinary_qualified:
            raise ReleaseRuleError("只能经正常出口释放普通合格留样；不合格样不得按普通留样放出")
        if not sample.count_confirmed:
            raise PhysicalCountMismatch("实物未盘点确认，不能出库")
        releasable = round(sample.remaining_ml - freeze.minimum_retain_ml, 6)
        if releasable < -1e-9:
            raise ReleaseRuleError("最低留样量超过实物剩量")
        if volume_ml is None:
            volume_ml = max(0.0, releasable)
        volume_ml = round(float(volume_ml), 6)
        if volume_ml <= 0:
            raise ReleaseRuleError("可放行体积为 0；该冻结只能继续保留最低留样")
        if volume_ml > releasable + 1e-6:
            raise ReleaseRuleError(
                f"申请/放行 {volume_ml:g}mL 超过最低留样后的可放行量 {releasable:g}mL")
        if sample.future_exact_lot_required and \
                sample.remaining_ml - volume_ml < freeze.minimum_retain_ml - 1e-6:
            raise ReleaseRuleError("后续仍需指定原批；预测近似色不能替代最低原批留样")

        self._outbound_seq += 1
        outbound_id = f"OUT-{at[:10].replace('-', '')}-{self._outbound_seq:04d}"
        receipt = OutboundReceipt(
            outbound_id=outbound_id, route=route or self.route,
            freeze_id=freeze_id, case_id=freeze.case_id,
            sample_id=sample.sample_id, source_tube=sample.source_tube,
            designated_lot=sample.designated_lot,
            recipient_id=recipient.principal_id, recipient_name=recipient.name,
            volume_ml=volume_ml, exit_id=exit_id, exit_kind="normal_exit",
            witness_id=witness_id, custodian_id=freeze.custodian_id,
            released_at=at, note=note or "见证人核对身份、合格性、实物剩量与最低留样后正常出库")
        record = asdict(receipt)
        envelope = self.ledger.append(record)

        sample.remaining_ml = round(sample.remaining_ml - volume_ml, 6)
        freeze.released_ml = round(freeze.released_ml + volume_ml, 6)
        freeze.outbound_ids.append(outbound_id)
        if sample.remaining_ml <= 1e-6 and freeze.minimum_retain_ml <= 1e-6:
            freeze.status = "released"
            freeze.released_at = at
        else:
            freeze.status = "partially_released"
        audit_env = self.audit.add({
            "kind": "sample-released-through-normal-exit", "at": at,
            "outbound_id": outbound_id, "freeze_id": freeze_id,
            "sample_id": sample.sample_id, "volume_ml": volume_ml,
            "recipient_id": recipient.principal_id, "exit_id": exit_id,
            "outbound_chain_hash": envelope["hash"],
        })
        return {"receipt": record, "outbound_envelope_hash": envelope["hash"],
                "audit_hash": audit_env["hash"], "freeze": asdict(freeze),
                "sample_remaining_ml": sample.remaining_ml}

    def record_conflict_decision(self, *, decision_id: str, meeting_id: str,
                                 witness_id: str, served: list[dict[str, Any]],
                                 deferred: list[dict[str, Any]],
                                 retain_until: str, at: str,
                                 rationale: str) -> dict[str, Any]:
        witness = self._principal(witness_id)
        if witness.role != "witness" or not witness.qualified:
            raise AccessDenied("只有合格见证席可作柜/会期冲突决定")
        decision = {
            "decision_id": decision_id, "meeting_id": meeting_id, "at": at,
            "cabinet_id": self.cabinet["cabinet_id"],
            "independent_cabinet_only": True,
            "witness_id": witness_id, "served": served,
            "deferred_or_denied": deferred, "retain_until": retain_until,
            "rationale": rationale,
        }
        self.conflict_decisions[decision_id] = decision
        self.audit.add({"kind": "cabinet-meeting-conflict-decision", **decision})
        return decision

    def shift_handover(self, *, from_witness_id: str, to_witness_id: str,
                       at: str) -> dict[str, Any]:
        old = self._principal(from_witness_id)
        new = self._principal(to_witness_id)
        if old.role != "witness" or new.role != "witness":
            raise AccessDenied("交班双方都必须是见证席")
        ledger_ok, ledger_msg = self.ledger.verify()
        report = {
            "handover_id": f"HANDOVER-{at[:10].replace('-', '')}-{len(self.handover_reports) + 1:03d}",
            "at": at, "from_witness_id": from_witness_id,
            "to_witness_id": to_witness_id, "cabinet_id": self.cabinet["cabinet_id"],
            "outbound_record_count": len(self.ledger.records),
            "outbound_ledger_tip": self.ledger.chain.tip,
            "outbound_chain_ok": ledger_ok, "outbound_chain_message": ledger_msg,
            "active_freezes": [asdict(f) for f in self.freezes.values()
                               if f.status != "released"],
            "released_freezes": [asdict(f) for f in self.freezes.values()
                                 if f.status == "released"],
            "conflict_decisions": list(self.conflict_decisions.values()),
            "audit_tip": self.audit.tip,
        }
        self.handover_reports.append(report)
        self.audit.add({"kind": "witness-shift-handover", "report": report})
        return report

    def audit_verification(self) -> dict[str, Any]:
        ok, message, _env = self.audit.verify_chain()
        return {
            "chain_name": "witness-audit",
            "chain_ok": ok,
            "message": message,
            "envelope_count": len(self.audit.envelopes),
            "tip": self.audit.tip,
        }


def verify_exported_chain(path: str | Path,
                          *, chain_key: str = "envelopes") -> dict[str, Any]:
    """重新核验导出的封存链 JSON（双方/交班见证均可独立执行）。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    envelopes = data[chain_key] if isinstance(data, dict) and chain_key in data else data
    previous = GENESIS
    for env in envelopes:
        ok, message = verify_envelope(env, previous)
        if not ok:
            return {"chain_ok": False, "message": message,
                    "record_count": len(envelopes), "tip": previous}
        previous = env["hash"]
    return {"chain_ok": True, "message": "ok",
            "record_count": len(envelopes), "tip": previous}


def reconcile_ledger_after_handover(path: str | Path,
                                     *, sample_id: str | None = None,
                                     freeze_id: str | None = None,
                                     outbound_id: str | None = None) -> dict[str, Any]:
    """交班后的新见证人从磁盘真实出库台账重链并查回记录。"""
    ledger = OutboundLedger.load_jsonl(path)
    ok, message = ledger.verify()
    filters = {k: v for k, v in (
        ("sample_id", sample_id), ("freeze_id", freeze_id),
        ("outbound_id", outbound_id)) if v is not None}
    found = ledger.find(**filters) if filters else ledger.records
    return {
        "ledger_path": str(path),
        "chain_ok": ok,
        "chain_message": message,
        "record_count": len(ledger.records),
        "tip": ledger.chain.tip,
        "filters": filters,
        "found_records": found,
    }
