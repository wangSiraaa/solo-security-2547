"""外地实验室：收到履历后独立核源，并实际调出模拟色样。

外地实验室不接受“柜子合格”这类汇总结论；它重算全部封存哈希链、核对
来源绑定，再按样管最不利热暴露推强度保留率。复验单写明已签配方剂量，
实际调样时每支分液器只能按自身可量取步长取整；独立比色台另持目标色卡，
只按 CIEDE2000 验收。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import color
from .sealing import verify_envelope

DELTA_E_LIMIT = 1.5
BASE_VOLUME_ML = 50.0
BASE_LOT_VOLUME_ML = 250.0
# 虚构强度衰减常数：5°C 等效小时 -> 染料强度保留率
STRENGTH_TAU_EQH = 1200.0
EPS_ML = 1e-9


class BaseLotShortage(RuntimeError):
    """指定原批不足以完成下一张色样，且承诺不允许静默换批。"""

    def __init__(self, order_id: str, requested_lot: str,
                 required_ml: float, remaining_ml: float):
        super().__init__(
            f"{order_id}：指定基液 {requested_lot} 不足 "
            f"（需 {required_ml:g}mL，余 {remaining_ml:g}mL）")
        self.order_id = order_id
        self.requested_lot = requested_lot
        self.required_ml = required_ml
        self.remaining_ml = remaining_ml


def packet_for(world: dict, tube_id: str) -> dict:
    """库方按管打包的完整履历（不含任何“柜子合格”汇总章）。"""
    return {
        "tube": tube_id,
        "chains": {
            "probes": world["probes"].export(),
            "bath": world["bath"].export(),
            "bulletins": world["bulletins"].export(),
            "events": world["events"].export(),
            "loggers": world["loggers"].export(),
        },
        "readings": {f"{k[0]}|{k[1]}": v for k, v in world["readings"].items()},
        "tube_record": world["tubes"][tube_id],
    }


def independently_verify(packet: dict) -> dict:
    """收件人独立重算每条封存链的哈希，并核对来源绑定字段。"""
    problems: list[str] = []
    for name, envelopes in packet["chains"].items():
        tip = "GENESIS"
        for env in envelopes:
            good, why = verify_envelope(env, tip)
            if not good:
                problems.append(f"{name}：{why}")
                break
            tip = env["hash"]

    tube_id = packet["tube"]
    receipt_id = packet["tube_record"].get("receipt_id")
    for env in packet["chains"]["loggers"]:
        rec = env["body"]["record"]
        if rec["id"] != receipt_id:
            continue
        if rec["bound_tube"] != tube_id:
            problems.append(
                f"回单 {rec['id']} 绑定 {rec['bound_tube']}，不是本管 {tube_id}")
        transport = [s for s in packet["tube_record"]["timeline"]
                     if s[2] == "transport"]
        if transport and tuple(rec["window"]) != (transport[0][0], transport[0][1]):
            problems.append(f"回单 {rec['id']} 时段与交接段不一致")
    return {"ok": not problems, "problems": problems}


def strength_retention(eq_hours: float) -> float:
    return math.exp(-eq_hours / STRENGTH_TAU_EQH)


@dataclass
class Dispenser:
    steps_ml: dict[str, float]

    def quantize(self, colorant: str, dose: float) -> float:
        step = self.steps_ml[colorant]
        return round(round(dose / step) * step, 6)


@dataclass
class RecheckOrder:
    order_id: str
    formula: str
    colorants: list[str]
    signed_doses_ml: dict[str, float]
    target_lab: tuple[float, float, float]
    base_lot: str
    status: str = "open"
    swatches: list[dict] = field(default_factory=list)
    doses_used_ml: dict[str, float] = field(default_factory=dict)
    base_used_ml: float = 0.0
    verdict: str = ""
    # 已签同批承诺默认沿用旧台的耗尽后兜底；新见证/同批案例显式置 False，
    # 此时只能从 order.base_lot 支取，不足即阻断，不得把后批记成原批。
    allow_base_substitution: bool = True
    base_switch_authorization: str | None = None
    authorized_base_lot: str | None = None

    def consume(self, doses: dict[str, float],
                tube_stock: dict[str, float]) -> dict[str, float]:
        for c, v in doses.items():
            if tube_stock[c] + 1e-9 < v:
                raise ValueError(f"{self.order_id}：{c} 剩余体积不足")
            tube_stock[c] -= v
            self.doses_used_ml[c] = self.doses_used_ml.get(c, 0.0) + v
        return tube_stock


class ExternalLab:
    def __init__(self, name: str, steps_ml: dict[str, float]):
        self.name = name
        self.dispenser = Dispenser(steps_ml)
        # 独立比色台自己持有的目标色卡（库方无法修改）
        self.target_cards: dict[str, tuple[float, float, float]] = {}
        # 按染料名记账的余量，以及染料 -> 实际来源样管
        self.tube_stock: dict[str, float] = {}
        self.source_tube: dict[str, str] = {}
        self.tube_colorant: dict[str, str] = {}
        self.tube_eqh: dict[str, float] = {}
        # 两个复验单须共享的基液批次；耗尽后才启用 BL-08（仅旧兼容模式）
        self.base_lots = {"BL-07": BASE_LOT_VOLUME_ML, "BL-08": BASE_LOT_VOLUME_ML}
        self.base_ledger: list[dict] = []
        # 同批新封容器的实物安排与库存变动；库存必须来自实物/封条，而非订单估算。
        self.base_containers: dict[str, list[dict]] = {}
        self.stock_movements: list[dict] = []

    def arrange_same_lot_container(self, container_id: str, lot: str,
                                   volume_ml: float, *, sealed_ref: str = "",
                                   note: str = "") -> dict:
        """登记库方为已确认承诺安排的同批密封容器，并增加该批实物余量。"""
        if volume_ml <= 0:
            raise ValueError("同批容器体积必须为正")
        before = self.base_lots.get(lot, 0.0)
        self.base_lots[lot] = before + volume_ml
        container = {
            "container_id": container_id,
            "lot": lot,
            "initial_ml": round(volume_ml, 6),
            "remaining_ml": round(volume_ml, 6),
            "sealed_ref": sealed_ref,
        }
        self.base_containers.setdefault(lot, []).append(container)
        movement = {
            "type": "same_lot_sealed_arrangement",
            "container_id": container_id,
            "lot": lot,
            "ml": round(volume_ml, 6),
            "balance_before_ml": round(before, 6),
            "balance_after_ml": round(self.base_lots[lot], 6),
            "sealed_ref": sealed_ref,
            "note": note,
        }
        self.stock_movements.append(movement)
        return movement

    def _base_available(self, order: RecheckOrder) -> bool:
        """下一色样所需 50mL 是否可按该单批次政策取得。"""
        requested = order.base_lot
        if self.base_lots.get(requested, 0.0) + EPS_ML >= BASE_VOLUME_ML:
            return True
        if order.authorized_base_lot and order.base_switch_authorization:
            return (self.base_lots.get(order.authorized_base_lot, 0.0)
                    + EPS_ML >= BASE_VOLUME_ML)
        if not order.allow_base_substitution:
            return False
        # 旧复验台兼容路径：原批耗尽后按既有演示切到 BL-08。
        return self.base_lots.get("BL-08", 0.0) + EPS_ML >= BASE_VOLUME_ML

    def _draw_base(self, order: RecheckOrder) -> str:
        """按订单批次政策取一张色样的基液，并逐笔记真实台账。

        禁止换批时只允许支取 order.base_lot；不足则抛 BaseLotShortage。
        兼容模式才允许原批不足时使用 BL-08，且台账同时保留 requested_lot，
        绝不能把后批的 charged lot 伪装成签过承诺的原批。
        """
        requested_lot = order.base_lot
        if self.base_lots.get(requested_lot, 0.0) + EPS_ML >= BASE_VOLUME_ML:
            lot = requested_lot
            substituted = False
            authorization = None
        elif order.authorized_base_lot and order.base_switch_authorization:
            lot = order.authorized_base_lot
            substituted = True
            authorization = order.base_switch_authorization
        elif not order.allow_base_substitution:
            raise BaseLotShortage(
                order.order_id, requested_lot, BASE_VOLUME_ML,
                self.base_lots.get(requested_lot, 0.0))
        else:
            lot = "BL-08"
            substituted = True
            authorization = order.base_switch_authorization
            if self.base_lots[lot] + EPS_ML < BASE_VOLUME_ML:
                raise ValueError(f"{order.order_id}：基液 {lot} 余量不足")
        if self.base_lots[lot] + EPS_ML < BASE_VOLUME_ML:
            raise ValueError(f"{order.order_id}：基液 {lot} 余量不足")
        self.base_lots[lot] -= BASE_VOLUME_ML
        order.base_used_ml += BASE_VOLUME_ML
        entry = {
            "order": order.order_id,
            "base_lot": lot,
            "requested_lot": requested_lot,
            "ml": BASE_VOLUME_ML,
            "substituted": substituted,
        }
        if substituted:
            entry["authorization_id"] = authorization
        self.base_ledger.append(entry)
        return lot

    def receive(self, packets: dict[str, dict], eq_hours: dict[str, float],
                target_cards: dict[str, tuple[float, float, float]]) -> dict:
        report = {}
        for tube_id, packet in packets.items():
            verdict = independently_verify(packet)
            report[tube_id] = verdict
            if verdict["ok"]:
                rec = packet["tube_record"]
                colorant = rec["colorant"]
                self.tube_stock[colorant] = rec["remaining_ml"]
                self.source_tube[colorant] = tube_id
                self.tube_colorant[tube_id] = colorant
                self.tube_eqh[tube_id] = eq_hours[tube_id]
        self.target_cards.update(target_cards)
        return report

    def _strengths(self, tubes_by_colorant: dict[str, str], worst: bool) -> dict[str, float]:
        return {
            colorant: (strength_retention(self.tube_eqh[tube_id]) if worst else 1.0)
            for colorant, tube_id in tubes_by_colorant.items()
        }

    def run_order(self, order: RecheckOrder,
                  tubes_by_colorant: dict[str, str]) -> RecheckOrder:
        for c, tube_id in tubes_by_colorant.items():
            if c not in self.tube_stock or self.source_tube.get(c) != tube_id:
                order.status = "rejected"
                order.verdict = f"{c} 无经独立核源的样管，拒绝凭汇总结论复验"
                return order

        # 已签配方剂量，经本台分液器步长量化后实际取液
        doses = {
            c: self.dispenser.quantize(c, order.signed_doses_ml[c])
            for c in order.colorants
        }
        nominal = self._strengths(tubes_by_colorant, worst=False)
        worst = self._strengths(tubes_by_colorant, worst=True)
        for strengths, tag in ((nominal, "nominal"), (worst, "worst-case")):
            if not self._base_available(order):
                order.status = "blocked"
                if order.allow_base_substitution:
                    order.verdict = (
                        f"基液批次不足，兼容换批路径也无可用 {BASE_VOLUME_ML:g}mL；"
                        f"已完成 {len(order.swatches)} 张色样，按真实耗量与台账保留")
                else:
                    remaining = self.base_lots.get(order.base_lot, 0.0)
                    order.verdict = (
                        f"指定原批 {order.base_lot} 仅剩 {remaining:g}mL，"
                        f"不足下一张色样所需 {BASE_VOLUME_ML:g}mL；该承诺标记不得换批，"
                        f"停止支取且不把后批记为 {order.base_lot}；"
                        f"已完成 {len(order.swatches)} 张色样按真实台账保留")
                return order
            self.tube_stock = order.consume(doses, self.tube_stock)
            lot = self._draw_base(order)
            lab = color.lab_of(doses, strengths)
            de = color.ciede2000(lab, order.target_lab)
            order.swatches.append({
                "tag": tag, "doses_ml": dict(doses), "base_lot": lot,
                "strengths": dict(strengths),
                "lab": tuple(round(v, 3) for v in lab),
                "delta_e00": round(de, 4),
                "bench": "独立比色台（自持目标色卡）",
                "pass": de <= DELTA_E_LIMIT,
            })
        order.status = "closed"
        if all(s["pass"] for s in order.swatches):
            order.verdict = (
                f"办结通过：名义与最坏允许变化两张色样 ΔE00 均 ≤ {DELTA_E_LIMIT}，"
                f"按实际混色与耗量通过")
        else:
            failed = [s["tag"] for s in order.swatches if not s["pass"]]
            order.verdict = (
                f"办结拒收：{','.join(failed)} 色样超出已签色差限 "
                f"ΔE00 {DELTA_E_LIMIT}，按实际混色与耗量拒收")
        return order
