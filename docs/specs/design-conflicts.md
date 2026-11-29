# HARA 设计冲突清单（DESIGN CONFLICTS）

> 日期：2026-11-29
> 原则：**保留原问题原文，不改原裁决**。本文只做定位、冲突分析与阶段建议。
> 涉及：D1、D2、D6、D9、D17–D19。

---

## 0. 014 状态：本轮未解决任何 D 项，只登记新增项

指令 014 只处理两件协议级 P0（Ledger 幂等键冲突、Fencing 重启语义），**未触碰**下列任何一条：

| D | 014 后状态 |
|---|---|
| D1 `features.json` 三断言 | 未解决 |
| D2 VERIFY 验证者/条件/期限 | 未解决 |
| D6 SafetyGrant | 未解决（仍 PENDING） |
| D9 外部推理计额 | 未解决 |
| D17 `grant_freeze` 上限 | 未解决 |
| D18 凭据撤销机制 | 未解决 |
| D19 跨窗口 `in_flight` 债务 | 未解决 |

**因 014 而新增（同样未裁决）**：

| D | 内容 | 来源 |
|---|---|---|
| **D30** | `operation_id` 的 `<n>` 序号由谁维护（调用方 or 账本代生成） | Ledger SPEC §12 |
| **D31** | 同 `operation_id` 但参数不同（qty 变了）算 `id_conflict` 还是新意图 | Ledger SPEC §12 |
| **D32** | PRE 重启后是 Coordinator 推还是 PRE 拉 | Fencing SPEC §11 |
| **D33** | 未来跨重启 Fencing 的"可信启动世代"由谁提供 | Fencing SPEC §11 |
| **D34**（015） | 消耗型的"未用预留到期"：直接作废还是退回 available | Ledger SPEC §11 |
| **D35**（015） | 占用型 `RELEASE(from=occupied)` 是否需要独立的"终止占用"确认 | Ledger SPEC §11 |

**015 补充说明**：

- 014 把 D30/D31 列为未决，**015 已裁决**：D30 → 调用方维护序号、账本只校验唯一性；D31 → 同 ID 不同参数返回 `ID_CONFLICT`；
- 015 新增两条 D34/D35，仍待裁决；
- D1/D2/D6/D9/D17–D19 **本轮仍未触碰**，判断不变：真正卡住实施的仍是 **D1 与 D2**。

**结论**：014 之后，**真正卡住实施的仍是 D1 与 D2**。本轮不改变这一判断。

---

## 冲突总览

| 编号 | 冲突严重度 | 是否会立刻卡住实施 | 建议处理阶段 |
|---|---|---|---|
| D1 | **P0** | 是（阶段 4 一实施就红） | 阶段 4 之前，需负责人裁决 |
| D2 | **P0** | 是（VERIFY 分支无法收口） | 阶段 3–4 之间 |
| D6 | P1 | 否（可按"不存在"实现） | 阶段 2 之前确认 |
| D9 | P1 | 否（可暂按零预算处理） | 阶段 5 之后 |
| D17 | P2 | 否（单节点无重启） | 阶段 6 |
| D18 | P2 | 否（可用短有效期替代） | 阶段 6 之后 |
| D19 | P1 | 否（但会导致持续超发） | 阶段 5 |

---

## D1 · `features.json` 三条断言与守恒冲突

### 原始问题（保留原文）

> v1.4 §13.1 D1：`features.json` 三条断言（F11：`risk5_transfer count==2`、`risk7_manual pending==1`、`risk9_recheck pending==0`）与 R4/R3 冲突。指令禁止修改，请裁决：授权在 S8 修正，还是保留由审查者另发指令。

### 涉及位置

| 类型 | 位置 | 内容 |
|---|---|---|
| 配置 | `features.json` | F11 的 `verified` 数组，6 条断言 |
| 代码 | `hara_sim/risk.py` | `LeaseManager._grant()`（只 append，不扣源）→ 与 `count==2` 对应 |
| 代码 | `hara_sim/risk.py` | `approve()`（`pending.remove` 在重算之前）→ 与 `pending==1` / `pending==0` 对应 |
| 检查器 | `hara_sim/invariants.py` | `check_r1()` 只查流程，不查账 |

### 与新架构的冲突

| 现断言 | 将来语义（Ledger 实现后） | 冲突表现 |
|---|---|---|
| `risk5_transfer: count == 2` | 转移是**原子两步**：源 remaining 减少 + 目标新建。活跃 reservation 可能仍是 2 条，但**总量不变** | `count==2` 恰好把"重复记账"固化成期望；一旦实现扣减，`count` 仍可能是 2，但**总量**变了 → 断言本身无法区分对错 |
| `risk7_manual: pending == 1, count == 0` | 审批应有终态（APPROVED / REJECTED / EXPIRED） | 断言要求"永远挂起"，与"审批可成功"直接矛盾 |
| `risk9_recheck: pending == 0` | 该场景实际是"复审被拒"，会把"被拒"记成"已处理" | 掩盖了"审批从未成功过"这一事实 |

**核心冲突**：这三条断言是为**错误的实现**写的，`features.json` 又是**构建期硬闸门**（不通过就不出页面）。因此：

```
若不改断言 → 实现正确时闸门必红，且无法区分"代码错"还是"断言错"
若改断言   → 违反"不得为通过而改测试预期"的既有纪律
```

### 建议处理阶段

**阶段 4 之前**由架构负责人给出明确裁决，二选一：

- **方案 A**：授权在阶段 4 一并修正这三条，并在 `features.json` 里加 `revised_reason` 字段留痕；
- **方案 B**：保留原断言，但把它们从 `verified` 降级为 `legacy_expectation`（不参与闸门），另写新断言覆盖正确语义。

**本文不作选择。**

---

## D2 · VERIFY 的验证者 / 条件 / 期限未定

### 原始问题（保留原文）

> v1.5 §10.1 D2：VERIFY 的**验证者 / 条件 / 期限**。只留接口，不填业务规则。

### 涉及位置

| 类型 | 位置 | 内容 |
|---|---|---|
| 代码 | `hara_sim/risk.py` | `RiskAssessor._level()` 产出 `RISK-2 → VERIFY`；`PendingRequest.verify_state` 取值含 `AWAITING` |
| 设计 | `HARA-RESOURCE-LEDGER-SPEC.md` §3.2 | `CONSUME` 需要 reservation 有 remaining |
| 设计 | `HARA-MINIMUM-SIMULATION-MODEL.md` §5 | O2 的检查序列第 4 步是额度 |

### 与新架构的冲突

VERIFY 的语义是"先给保底（q_min），验证通过后再补到 q_pref"。落到新账本上：

```
RESERVE(q_min) → state=ACTIVE
验证 PASS → RESERVE(q_pref − q_min) → 两条 reservation 或合并为一条
验证 FAIL → 保持 q_min，不再追加
验证 TIMEOUT → ？  ← 这里没有定义
```

若 `verify_state` 永远停在 `AWAITING`：

- 该 reservation 会**一直占着 q_min**，直到 TTL 过期；
- `held` 被长期占用，`avail` 偏小；
- 守恒检查器不会红（账是平的），但**系统能力被静默吃掉**。

**这是"不会报错的错误"**，比报错更危险。

### 建议处理阶段

**阶段 3–4 之间**，做最小决定（不填业务规则，只定工程闭环）：

1. `AWAITING` 的 reservation 加 **TTL 兜底**：到期自动 `RELEASE(reason=verify_timeout)`；
2. 保留 `verify_state=TIMEOUT_PENDING_POLICY` 的标记，但**不据此追加额度**；
3. 验证者与条件仍为空，等规范补齐。

这样既不虚构业务规则，也不会长期占额。

---

## D6 · 运行期是否允许 SafetyGrant

### 原始问题（保留原文）

> v1.6 §6：D6 保持未决。v1.7 的所有规则按"SafetyGrant 不存在"编写。

### 涉及位置

| 类型 | 位置 | 内容 |
|---|---|---|
| 代码 | `hara_sim/runtime.py` | `Budget.critical` 仅 `safety` 一项为 `True`；启动分配从 `safety_reserve` 划池 |
| 代码 | `hara_sim/run.py` | `safety_min` 由 `critical` 预算的 `minimum` 得出 |
| 设计 | `HARA-RESOURCE-LEDGER-SPEC.md` §3.1 | `RESERVE` 的池资格校验 |

### 与新架构的冲突

若不存在运行期 SafetyGrant：

- safety 池在启动后**只能减少不能增加**；
- 故障时 Safety 若需要更多保护资源（例如更多 bus 配额做急停广播），**无法申请**；
- 账本里 safety 的 reservation 是"一次性写死"的，与"资源动态治理"的直觉冲突。

但不存在的代价也可接受：**Safety 的保护能力来自硬件直连，不来自资源额度**（见 Fencing SPEC §13 与最小仿真模型 O6）。

### 建议处理阶段

**阶段 2 之前**确认一句即可：最小仿真是否需要"Safety 在运行期扩容"。

- 若**不需要** → 按现有设计直接实现，D6 不影响；
- 若**需要** → 必须先定义 `SafetyGrant` 的签发与验证，否则 safety 池在账本里无法增长。

---

## D9 · 外部推理是否计入 `maximum`

### 原始问题（保留原文）

> v1.6 §7.4 / v1.7 D9：外部推理是否计入 maximum；v1.6 采用"不计额度但必留痕"。

### 涉及位置

| 类型 | 位置 | 内容 |
|---|---|---|
| 代码 | `hara_sim/llm_agent.py` | 全文零资源入口调用；`ENDPOINT` + `urlopen(timeout=45)` |
| 场景 | `scenarios/70–73_llm_*.json` | 只声明 `agents.enabled`，无 `runtime`/`requests` |
| 设计 | `HARA-RESOURCE-LEDGER-SPEC.md` §8 C4 | 每条 `held` 必须可溯源到 `RESERVE` |

### 与新架构的冲突

| 若"不计入" | 后果 |
|---|---|
| `llm_agent` 消耗外部推理 | 账本里没有对应 reservation |
| C4（持有可溯源） | 对它**不成立**——但也不会红，因为它压根不入账 |
| 结论 | 等于承认"存在一类消耗不受账本管辖"，这是**审计盲区** |

| 若"计入" | 后果 |
|---|---|
| 需要新增资源类 `inference` | 规范 §3 只有六类，需先改规范 |
| 需要计量外部字节/调用数 | 需要 `ExternalCall` 台账与账本打通 |

### 建议处理阶段

**阶段 5 之后**（先把本地 cpu/bus 的账跑通，再谈外部）。

过渡期建议：`llm_agent` 采用 **`maximum=0` 的显式零预算声明** + 每次调用留痕。理由：让"它在账本里存在"这件事成立，而不是无声地在账外。

---

## D17 · `grant_freeze` 真空期是否设上限

### 原始问题（保留原文）

> v1.8 §14.1 D17：`grant_freeze`（epoch 切换后的授权真空期）是否设上限。

### 涉及位置

| 类型 | 位置 | 内容 |
|---|---|---|
| 设计 | 设计文档 v1.8 §1.3 | epoch 变化 → `consumable=∅`，直到首个快照应用 |
| 代码 | — | 现有工程无 epoch，故无对应实现 |

### 与新架构的冲突

单节点、无重启的最小仿真里，**真空期不会自然出现**（除非主动制造 restart）。因此：

- 若不设上限：不可测；
- 若设上限：需要定义"超时后怎么办"（放行？报警？降级？），而那是业务策略。

### 建议处理阶段

**阶段 6**（epoch + 旧授权隔离那一阶段）。单节点可先只**记录时长**（`freeze_duration_us`），不设阈值。

---

## D18 · TaskAuthority 撤销凭据的机制

### 原始问题（保留原文）

> v1.8 §14.1 D18：TaskAuthority 撤销凭据的机制（`Revoked` 记录未实现）。

### 涉及位置

| 类型 | 位置 | 内容 |
|---|---|---|
| 设计 | `HARA-RESOURCE-LEDGER-SPEC.md` §4 | 幂等键 `operation_id` |
| 设计 | v1.8 §4.3 | 凭据一次性消费（`RecoveryCredUsed`） |

### 与新架构的冲突

- 一次性消费可以靠账本 `operation_id` 表达（已有机制）；
- 但"**撤销一张尚未使用的凭据**"需要一张**凭据登记表**（cred → state），那是**新的一本账**；
- 若不建这张表，撤销只能靠**短有效期**近似。

### 建议处理阶段

**阶段 6 之后**。最小仿真用"短 `valid_until_us`"替代撤销，并在文档里写明"撤销机制未实现"。

---

## D19 · 跨窗口 `in_flight` 债务是否影响下一窗口预扣

### 原始问题（保留原文）

> v1.8 §14.1 D19：跨窗口 `in_flight` 债务是否影响下一窗口预扣（当前只记录）。

### 涉及位置

| 类型 | 位置 | 内容 |
|---|---|---|
| 设计 | `HARA-RESOURCE-LEDGER-SPEC.md` §3.2 | `CONSUME` 按 qty 扣 |
| 设计 | v1.8 §8.4 | `in_flight` 跨窗口持有，到达窗口结算 |

### 与新架构的冲突

```
若债务不计入下一窗口预扣 → 可以跨窗口持续超发（债务累积）
若计入                 → 窗口结算需要跨窗口状态，账本要记"窗口间债务"
```

二者都必须显式选一个，**不能沉默**——沉默的效果等同"不计入"，即持续超发。

### 建议处理阶段

**阶段 5**（执行链接入额度时一并定），因为 `bus` 的预扣与额度在同一处代码里。

---

## 跨项冲突（不属 D 编号，但必须提）

### X1 两本账不能并存

`ResourceRegistry` 与 `LeaseManager.leases` 与新的 `Ledger` **三者不能同时存在**。

- 只做 Ledger 不迁移 → 两本账（更糟）；
- 只迁移启动、不迁移运行期 → 中间态三本账（最糟）。

**结论**：Ledger + 启动迁移 + 运行期迁移必须**同批**完成，不可分批上线。

### X2 Arbiter Token 与 Fencing gen 不是同一个东西

| 对象 | 管什么 | 不得合并的原因 |
|---|---|---|
| `Arbiter` 令牌 | **执行授权**（谁能发运动指令） | 已被 I1–I6 验证，属基线 |
| Fencing `gen` | **会话/资源代际**（谁的话还算数） | 与执行权限正交：一个 Executor 可以有执行权但代际已过期 |

合并会让"撤权"与"换代"两个语义纠缠，且会改动既有基线。

### X3 现有 `ResourceRegistry` 的负数漏洞必须先关

Ledger 的 `RESERVE` 前置已有 `qty>0`，但只要 `ResourceRegistry` 还在被调用，漏洞就仍在。**迁移完成前，任何"资源受控"的结论都不成立**。

---

## 结论

| 结论 | 说明 |
|---|---|
| 真正卡住实施的是 **D1 与 D2** | 前者是闸门冲突，后者会造成"不报错的错误" |
| D6 / D9 需要一句确认即可 | 不确认也能按默认路径走，但必须写明默认值 |
| D17–D19 可延后 | 单节点最小仿真不触发 |
| X1 是硬约束 | 迁移必须同批 |
| 本文未修改任何原裁决 | 仅定位与建议 |
