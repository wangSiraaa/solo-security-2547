# 离线染料留样库（虚构配方 + 模拟温度）

纯 Python 标准库实现，无网络、无第三方依赖。所有染料、批号、温度曲线与文书
均为虚构，仅用于演示“温度记录断段时，哪些样管还能作为外地复验基准”的完整判定链。

## 运行

```bash
python3 -m dye_archive.run_demo          # 旧复验台端到端演示，落 demo_result.json
python3 -m dye_archive.run_witness_demo  # 同批承诺 + 见证冻结/释放，落 witness_result.json
python3 -m dye_archive.witness_handover  # 交班后从 witness_outbound.jsonl 重链查回
python3 -m dye_archive.witness_verify    # 同时核验出库台账与 witness_audit_chain.json
python3 known_issues/shared_base.py      # 同批基液合同回归（直接运行已带路径引导）
python3 -m unittest discover -s tests
```

旧点证据 worktree 留在 `.worktrees/old-point`（detached at `bd8b5da`）；
重新采集旧点失败台账可运行 `python3 evidence/capture_old_worktree.py`。

## 规则到代码的映射

| 题设要求 | 实现位置 |
| --- | --- |
| 已封原读数、参考浴校正、失准公告、移架/开门/过秤/跨柜事件 | `archive.build_world` |
| 不可拆换封存件、收件人重算哈希链、来源绑定（管/时段/柜）核验 | `sealing.py`、`lab.independently_verify` |
| 真实回单贴给另一管/另一时段不算有效履历 | `T-LOG-04` 实绑 T-07；`verify_provenance` 判否 |
| 同层参考 + 允许温变速率夹出缺口逐小时上下限 | `archive.hourly_envelope`（`gap-clamp`/`oot-clamp`） |
| 跨架关联不确定度、开门/过秤局部余量 | `CROSS_SHELF_U`、`EVENT_U` |
| 对该管最不利暴露（逐小时上限，5°C 等效小时）与预算 | `worst_exposure`、`BUDGET_EQH` |
| 路线 A（随管封存小组）/ 路线 B（逐管逐段重建）取舍 | `application.build_application`，本演示选 B |
| 正常申请须用两支可领留样 | 基线仅 T-01、T-02 可领，申请 `APP-2026-0042` |
| 实验室自定色差限、步长、剩余体积、共享基液 | `lab.ExternalLab`、`RecheckOrder` |
| 按最坏允许变化实际调模拟色样，独立比色台自持色卡 | `run_order` 出 nominal + worst-case 两张色样 |
| 任一合法履历取值都兑现已签色差 | 两张色样均按 `DELTA_E_LIMIT = 1.5` 验收 |
| 缩窄一个参考浴更正限使一组可领 | `apply_narrow_bath`：T-03 由不可领变可领 |
| 还原履历、单换一支分液器步长 | `restore_t04_receipt`；B 步长 0.02 → 0.14 mL |
| 两张共用基液复验单按实际混色与耗量分别办结 | `base_ledger` 逐笔记账，RV-101 过、RV-102 拒收 |
| 旧点 worktree 复跑同批承诺，固定 BL-07 耗尽后旧台静默切 BL-08 的证据 | `.worktrees/old-point`、`evidence/capture_old_worktree.py`、`evidence/old_worktree_findings.json` |
| 签批原批不得被后批顶替；不足即按真实前序耗用阻断 | `lab.RecheckOrder.allow_base_substitution`、`lab.ExternalLab._draw_base`、`run_demo.py` 第 4/4b 节 |
| 双方可分别核对的见证冻结、权限边界、正常出口与交班查回 | `witness.py`、`run_witness_demo.py`、`witness_handover.py` |
| 同一案只改生产用量或只变见证资格的留样差异 | `witness.evaluate_retention`、`tests/test_witness.py` |

## 五管基线结论（宽校正窗 ±0.80°C，预算 295 等效小时）

- **T-01（A）/ T-02（B）：可领**，履历完整，外部实验室据此正常申请。
- **T-03（C）：不可领**，P3 缺口 30h 重建后 297.3 等效小时超限；缩窄参考浴
  至 ±0.10°C 后降到 293.6，转为可领。
- **T-04（A）：不可领**，跨柜回单误贴 T-07 的真实回单；还原正确回单后核源通过，
  但运输段最不利温度仍使其超过热预算，故仍不可领（核源与暴露是两道独立关）。
- **T-05（C）：不可领**，同时经过 P3 缺口与 P4 失准段，重建 70h 后显著超预算。

## 关键虚构参数

`archive.py`：240h 模拟、四层等温偏差、`RATE_LIMIT=0.35°C/h`、
`CROSS_SHELF_U=0.60°C`、`BUDGET_EQH=295`。
`lab.py`：`STRENGTH_TAU_EQH=1200`、色差限 `ΔE00 ≤ 1.5`、基液 50mL/色样。

## 2026-12-08 新增：同批承诺、基液不足与见证释放

### 1. 旧点 worktree 先保留“错误流水”证据

主工作区之外新建并保留了一个 detached worktree：

```bash
git worktree add --detach /workspace/.worktrees/old-point bd8b5da
```

在旧点运行 `known_issues/shared_base.py` 会失败：第二轮四张色样中，
RV-101 nominal 取走 BL-07 最后 50mL 后，旧台在 RV-101 worst-case
静默改用 BL-08。证据已固化到 `evidence/old_worktree_findings.json`：

- 第一轮控制对真实消耗 BL-07 200mL，第二轮开始时 BL-07 仅剩 50mL；
- 第二轮台账第 1 笔仍为 BL-07 50mL，余额归零；
- 第 2 笔（RV-101 worst-case）首次被记为 BL-08 50mL；
- 旧合同要求第二轮所有色样批次都属于 `{BL-07}`，因此退出码为 1。

### 2. 主工作区把“同批承诺”做成显式批次政策

`RecheckOrder` 新增 `allow_base_substitution`、`base_switch_authorization`
和 `authorized_base_lot`。新的一对已确认练习单标记为 `named_lot_only`：

- 库方先按实物封条登记同批容器 `BL-07-C2`（200mL，封条
  `SEAL-BL07-C2-20261208`），不是按订单需求凭空增加库存；
- B 分液器步长仍从 0.02 改为 0.14mL，因此 RV-101 两张色样仍通过，
  RV-102 worst-case 仍为 ΔE00=1.700 拒收；
- 四张第二轮色样全部实取 `BL-07`，`known_issues/shared_base.py` 现在通过；
- 4b 对照把 BL-07 实物设为 120mL：RV-101 完整消耗 100mL，
  RV-102 第一张色样前发现仅剩 20mL，订单置为 `blocked`，
  不产生未开工色样的臆造耗量，也不把 BL-08 写成 BL-07；
- 授权换批对照 `RV-201-AUTH` 中，BL-07 仅 30mL 且有
  `AUTH-BL07-BL09-20261208`，才允许实取 BL-09；台账同时保留
  `requested_lot=BL-07`、`charged_lot=BL-09`、`substituted=true`
  和授权号。

### 3. 见证席的可核对冻结与一次真实释放

`witness.py` 实现了双方可分别核对的见证案 `CASE-DYE-2026-1208-WITNESS`，
唯一独立见证柜为 `WC-01`，两个实际剩量在不同托盘分隔并经保管员盘点：

| 留样 | 关联承诺/争议 | 实物剩量 | 冻结与最低保留 | 会前处置 |
| --- | --- | ---: | --- | --- |
| `EWS-01`（源 T-01 / `L-A-1`，普通合格） | RV-101 早期存样 | 12.0mL | `FZ-RV101-E01`，最低 0mL，合法领用依据 | **13:42 全额实释** |
| `JWS-02`（源 T-02 / `L-B-1`，普通合格） | RV-102 超差后的双方延时复验 | 10.0mL | `FZ-RV102-J02`，双方共签，最低保留 8mL | 继续冻结至 2026-12-09 18:00 |

因此，开会前能真正解除的是 **RV-101 关联的 `FZ-RV101-E01 / EWS-01`**：
受领人 `P-A` 经正常出口 `EXIT-NORMAL-01` 取得 12mL，出库号
`OUT-20261208-0001`，哈希台账见 `witness_outbound.jsonl`。
`FZ-RV102-J02` 不能用 ΔE 近似预测色取消，因为次日延时复验仍需
T-02 的指定原批 `L-B-1` 和最低 8mL 实物。

权限边界由代码强制执行：

- 样品保管员 `KEEPER-WC01` 可查自己柜管冻结依据和位置；
- 当事人 `P-B` 可查共同冻结依据，但返回快照中的配方号与柜位被裁掉；
- `P-A` 查询 `EWS-01` 保管位置、`P-B` 查询 `JWS-02` 配方、
  无关第三人 `P-X` 查询共同冻结，均抛 `AccessDenied` 并写入结果；
- 生产处 `P-B` 提交的材料只包含真实试色耗量、同批容器安排、
  追加式基液台账、120mL 缺口记录、旧 worktree 证据和授权换批记录，
  不包含“按最初订单估算库存”的数字。

### 4. 单变量留样差异

`witness_result.json -> sensitivity` 给出同一案 `SENS-CASE-20261208`：

- **只改生产用量**：封管 10mL、最低保留 4mL、申请 3mL 不变。
  基线计入 RV-101+RV-102 真实染料合计 `3.16mL`，剩量 6.84mL，
  最多放行 2.84mL，留样 4.00mL；把计入用量改为 RV-102 一单真实
  `1.84mL` 后，剩量 8.16mL，放行 3.00mL，留样 5.16mL；
  **留样差异 +1.16mL**。
- **只变见证资格**：用量仍为 3.16mL、申请 2mL、双方共签不变。
  合格独立见证可放行 2mL，留样 4.84mL；资格失效时不得解冻，
  放行 0mL，留样 6.84mL；**留样差异 +2.00mL**。

### 5. 两条柜/会期路线与交班查回

演示同时保留两条合法路线：

- **路线 A（选定，`separate_scopes`）**：先确认 E-01=12mL、J-02=10mL
  已在同一独立柜内分托盘隔离，按各自范围释放 E-01；冲突决定
  `CD-20261208-01` 记录 J-02 今日不再向第三方放行，保留至次日 18:00。
  16:30 林见向周班交班后，`python3 -m dye_archive.witness_handover`
  从 `witness_outbound.jsonl` 重算 SHA-256 链并查回
  `OUT-20261208-0001`；交班报告另存 `witness_handover_report.json`。
  `python3 -m dye_archive.witness_verify`
  还会独立核验 `witness_audit_chain.json` 中的冻结、权限、释放和交班事件链。
- **路线 B（备选，`preserve_joint_then_next_day`）**：会前优先封存
  J-02 共同样本，E-01 顺延一天；次日独立复核安排后，于 11:05
  释放 E-01，出库号 `OUT-20261209-0001`，记录在
  `witness_outbound_route_b.jsonl`，哈希链同样可验证。

结构化完整结果在 `witness_result.json`；新增回归在
`tests/test_witness.py`，当前全套 14 个 unittest 均通过。
