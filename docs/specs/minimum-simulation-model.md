# HARA 最小仿真对象模型（MINIMUM SIMULATION MODEL）

> 日期：2026-11-29
> 状态：**设计稿，未实施**。基线见 `HARA-BASELINE-FREEZE.md`。
> 目的：定义"能验证什么、不能验证什么"的对象边界，防止把单节点结果说成分布式结论。

---

## 0. 第一阶段的总声明

**第一阶段是单节点。**
即使在单节点，**Resource Executor 与受保护资源入口必须是两个不同对象**。

理由：如果把二者合并成一个类，将来拆开时"Executor 有权限"与"入口接受代际"这两个判断会被写在一起，届时无法证明哪个判断在起作用——**也就无法声称验证过 Fencing**。

**本阶段允许声称**：代际安装、barrier 生效、旧代际在入口被拒、Executor 重启后 fail-closed。
**本阶段不允许声称**：分布式 Fencing、分区下的旧授权隔离、多 Coordinator 的收敛。

---

## 1. 六个对象

| # | 对象 | 职责（一句话） | 与现有代码的关系 |
|---|---|---|---|
| O1 | **Coordinator** | 代际签发、资源申请审批、转移决策 | **部分复用** `agents.Orchestrator`（现有中央协调体，含 goal 下发）；新增代际与账本调用 |
| O2 | **Resource Executor** | 本地执行前的授权+额度校验，通过才下发 | **直接复用** `modules.Executor`，在 `_on_cmd` 的检查序列里插入额度查询 |
| O3 | **受保护资源入口（PRE）** | 维护 `max_accepted_gen`，拒绝被围栏的操作 | **全新对象**，不得与 O2 合并 |
| O4 | **Resource Ledger** | 资源事实的 append-only 账本与派生 | **全新**，替代 `ResourceRegistry` 与 `LeaseManager.leases` |
| O5 | **Resilience** | 故障检测 → 隔离 → 恢复 → 对账的编排 | **部分复用**：检测逻辑散在 `Safety.on_tick` / `Comms` / `Perception`，需抽出为独立主体 |
| O6 | **Local Safety Guard（约束点）** | 在本地强制执行安全约束，**不经总线、不经账本** | **直接复用** `modules.Safety`（`_enter_hold` / `_zero` 硬件直连） |

---

## 2. 逻辑独立 vs 可复用

### 2.1 必须逻辑独立（即使同一进程、同一文件）

| 对 | 为什么不能合并 |
|---|---|
| O2 Executor ↔ O3 入口 | 合并后无法区分"我有没有权限"与"入口接不接受我的代际"；Fencing 验证失去意义 |
| O4 Ledger ↔ O1 Coordinator | 合并后"账本"成为协调器的私产，无法独立对账 |
| O5 Resilience ↔ O6 Safety | Safety 是**最后一道**（硬件直连），Resilience 是**管理动作**（可能出错）；合并会让"恢复失败"污染安全判断 |
| O3 入口 ↔ O6 Safety Guard | 入口管代际，Guard 管安全；两者都作用于同一资源，但判据不同（前者 gen，后者 HOLD/限速） |

### 2.2 可直接复用（不改语义）

| 对象 | 复用点 | 不动的原因 |
|---|---|---|
| O2 | `Executor._on_cmd` / `_on_verify` / `_forward` / `_zero_out` | 已被 50 条测试与 5 个负控制守住 |
| O6 | `Safety._enter_hold` / `_zero` | 硬件直连是既定基线，动了就失去"独立安全路径" |
| 全部 | `kernel` / `bus` / `protocol` / `world` / `trace` / `faultlayer` 框架 | 与本次新增无关，且是可复现性的地基 |

---

## 3. 对象状态：易失 vs 持久

| 对象 | 状态 | 易失/持久 | 重启后 |
|---|---|---|---|
| O1 Coordinator | `current_gen`、`gen_state(ISSUED/PARTIAL/CONFIRMED)` | **易失** | 全丢；重新从 `gen=0` 起 |
| O2 Executor | `auth_state(NO_AUTH/AUTH(G))`、`pending` 校验表 | **易失** | **NO_AUTH**，必须重新取 gen |
| O3 入口 | `max_accepted_gen` | **易失** | 归 `UNINIT`，需重新安装 |
| O4 Ledger | 事件日志（append-only） | **易失** | 全丢 |
| O5 Resilience | 检测状态、`unknown` 集合 | **易失** | 全丢 |
| O6 Safety | HOLD/ESTOP、心跳时间 | **易失** | 归初始态（重启即重新评估） |

**全对象易失。第一代没有任何持久状态。**

---

## 4. "模块状态重置" ≠ "崩溃恢复"

这一条必须写死，因为它最容易被含糊过去：

| 做法 | 是什么 | 不是什么 |
|---|---|---|
| `reset_module(name)`：清空模块字段、回到初始态 | **状态重置** | 不是崩溃恢复 |
| 冻结模块若干 tick 再解冻 | **模拟失联** | 不是进程崩溃 |
| 引擎进程退出再启动，全部状态归零 | **真正的崩溃** | 但**没有恢复**——只是一切从头 |

**只能说**："模拟了模块重启后的 fail-closed 行为"。
**不能说**："验证了崩溃恢复"。后者需要持久化 + 重放，本代不做（与 Ledger SPEC §9.2 一致）。

---

## 5. 对象间数据流（第一阶段）

```
                        ┌──────────────────────────┐
                        │ O1 Coordinator           │
                        │  · 签发 gen（ISSUED）     │
                        │  · 审批资源申请           │
                        └────┬──────────────┬──────┘
                    INSTALL(gen)         RESERVE/TRANSFER
                             │                │
                             ▼                ▼
                  ┌────────────────┐   ┌──────────────┐
                  │ O3 入口(PRE)    │   │ O4 Ledger    │
                  │ max_accepted_g │   │ events[]     │
                  └────────┬───────┘   └──────┬───────┘
                           │ gen 判定          │ 额度查询
                           ▼                  ▼
                  ┌─────────────────────────────────┐
                  │ O2 Resource Executor            │
                  │  gated → TTL → gen → 额度 → 下发 │
                  └──────────────┬──────────────────┘
                                 │ ACTUATOR_SET
                                 ▼
                  ┌─────────────────────────────────┐
                  │ O6 Local Safety Guard（约束点）  │
                  │  硬件直连，不经总线/账本          │
                  └─────────────────────────────────┘

        O5 Resilience：读 O1/O3/O4 状态 → 触发 MARK_UNKNOWN / RECONCILE / 隔离
```

**检查顺序（O2 内部，不可调换）**：

```
1. gated（Safety HOLD/ESTOP）       ← 安全优先
2. 指令 TTL 是否过期
3. 代际：token.gen ≥ 本地 max_accepted，且未过期     ← Fencing
4. 额度：该 reservation 还有 remaining                ← Ledger
5. 通过 → _forward
```

顺序理由：**安全 > 时效 > 代际 > 额度 > 执行**。任何一条不过，都不下发。

---

## 6. 单节点能验证什么 / 不能验证什么

| 能验证 | 判据 |
|---|---|
| 代际安装是两阶段的 | 签发后未 ACK 时状态必须为 `ISSUED/PARTIAL`，不得为 `CONFIRMED` |
| barrier 生效且不回退 | 入口升到 G 后，`gen<G` 的操作必须被拒，且 `max_accepted_gen` 不下降 |
| Executor 重启 fail-closed | 重置后未取 gen 前，任何指令都不下发（trace 有 `no_auth_drop`） |
| 额度不足即拒执行 | 无 reservation / remaining=0 时，指令被拒（新增场景） |
| 账本守恒 | **C1a–C14（统一引用 Ledger SPEC §9）** 在正常/异常场景下分别 PASS/FAIL |
| UNKNOWN 与对账 | MARK_UNKNOWN 后可用量不变；RECONCILE 后按确认值修正 |

| **不能验证** | 原因 |
|---|---|
| 分布式 Fencing | 单节点只有一个入口，无"部分入口未升级"的真实拓扑 |
| 分区下的旧授权隔离 | 需要两个真实对等节点；单节点只能模拟"入口不可达"，那是退化情形 |
| 多 Coordinator 收敛 | 本阶段不做 |
| 崩溃恢复 | 无持久化 |
| 真实网络乱序/重放 | 需新增 `reorder` / `duplicate` 故障类型（当前缺） |

---

## 6.5 014 修订：Fencing 验证范围收缩（必须与 §6 一起读）

本节由指令 014 追加，用于闭合"全部状态易失"与"代际永不回退"的冲突。

| 允许验证（可声称） | 不允许声称（`OUT_OF_SCOPE`） |
|---|---|
| Coordinator 运行期签发 | `OUT_OF_SCOPE:coordinator_restart` —— 重启后代际连续 |
| PRE 运行期安装且单调递增 | `OUT_OF_SCOPE:dual_restart` —— Coordinator 与 PRE 同时重启 |
| PRE 装新代际后拒旧代际 | `OUT_OF_SCOPE:pre_state_loss` —— PRE 丢状态后旧代际永不复活 |
| Executor 重启后 `NO_AUTH` | `OUT_OF_SCOPE:crash_recovery` —— 真正持久化崩溃恢复 |
| Executor 未取授权前不执行 | `OUT_OF_SCOPE:distributed_fencing` —— 分布式全局围栏 |
| PRE 重启后 `UNINIT` 且 fail-closed | 上述五项的一律不得用"单节点状态重置"替代验证 |

**三种状态变化必须分开命名**（详见 `HARA-FENCING-SPEC.md` §3.4）：

| 做法 | 准确说法 | 禁止说法 |
|---|---|---|
| `reset_module()` 清字段 | 模块状态重置 | "崩溃恢复" |
| 冻结若干 tick 再解冻 | 模拟失联 | "进程退出" |
| 进程退出再启动 | 真正的崩溃（无恢复） | "可恢复重启" |

**检查器行为**：标记为 `OUT_OF_SCOPE` 的场景必须**跳过判定**（既不能 PASS 也不能 FAIL），并在结果里显式列出跳过原因。不得让它"默默通过"。

### 6.6 第一阶段验收范围表（015 定稿）

| 场景 | 第一阶段要求 |
|---|---|
| PRE 正常升级代际 | **验证** |
| PRE 安装新代际后拒绝旧代际 | **验证** |
| PRE 重启进入 `UNINIT` | **验证** |
| PRE `UNINIT` 拒绝全部操作 | **验证** |
| Executor 重启进入 `NO_AUTH` | **验证** |
| Executor 未取授权前不执行 | **验证** |
| **PRE 重新初始化后旧 Token 重放** | **`OUT_OF_SCOPE`** —— 同代际重装 + 未过期时**会被接受**（Fencing SPEC F6b 已推演） |
| **Coordinator 重启后代际连续性** | `OUT_OF_SCOPE` |
| **Coordinator 与 PRE 同时重启** | `OUT_OF_SCOPE` |
| 崩溃恢复 / 持久化 | `OUT_OF_SCOPE` |
| 分布式全局 Fencing | `OUT_OF_SCOPE` |

**能力声明（可直接引用）**：

> 第一阶段验证的是**有限运行周期内的代际隔离**与**重启 fail-closed 行为**；
> 不是完整的跨重启 Fencing 保证。

### 6.7 账本检查器统一引用（016）

本模型不再自带一套账本判据，**统一引用** `HARA-RESOURCE-LEDGER-SPEC.md` §9：

| 编号 | 一句话 | 第一阶段是否可验 |
|---|---|---|
| C1a / C1b | 分类型池级守恒 | ✅（只验 C1a，因只实现消耗型） |
| C2 | `available ≥ 0` | ✅ |
| C3a / C3b | 分类型全局等式 | ✅（只验 C3a） |
| **C3c** | 逐预留**六桶**恒等 `qty = r+o+c+u+rel+tout` | ✅ |
| C4 | 持有可溯源（需 `origin_request_id`） | ✅ |
| C5 | 代际不倒退 | ✅ |
| C6 | `operation_id` 不重复生效、不跨 kind | ✅ |
| C7 | `event_id` 唯一 | ✅ |
| C8 | 状态由桶派生且转换合法 | ✅ |
| C9 | TRANSFER 原子守恒（仅 reserved→reserved） | ✅（占用型转移 `NOT_IMPLEMENTED_PHASE1`） |
| C10 | `unknown_batch_id` 只对账一次 | ✅ |
| C11 | 指纹一致 / `ID_CONFLICT` | ✅ |
| C12 | `RELEASE` 来源合法 | ✅ |
| C13 | UNKNOWN 只经 RECONCILE 退出 | ✅ |
| **C14** | 事件顺序完整性（原始追加序逐位校验、`ledger_seq` 连续唯一） | ✅ |

**第一阶段资源范围（016 定稿）**：

| 资源 | 类别 | 第一阶段 |
|---|---|---|
| `cpu` | 消耗型 | **实现** |
| `bus` | 消耗型 | **实现** |
| `ram` | 占用型 | 仅设计，`NOT_IMPLEMENTED_PHASE1` |
| `slot` | 占用型 | 仅设计，`NOT_IMPLEMENTED_PHASE1` |

**占用型相关检查器（C1b / C3b / C8 的 occupied 分支 / C9 的占用转移）在第二阶段实现前，只做设计验证，不得声称已通过代码测试。**

---

## 7. 第一阶段场景清单（建议，不实施）

| 编号 | 场景 | 期望 |
|---|---|---|
| MIN-01 | 正常：gen=1 CONFIRMED → 执行 → 额度够 | 指令下发，账本 held 与消费一致 |
| MIN-02 | 代际两阶段：签发后立即查询状态 | `ISSUED` 而非 `CONFIRMED` |
| MIN-03 | 旧代际：入口已装 G，来一条 gen=G−1 | 被拒（`fenced`），即使 token 未过期 |
| MIN-04 | Executor 重置后直接下发 | 被拒（`no_auth`），且 trace 有记录 |
| MIN-05 | 额度耗尽后下发 | 被拒（`no_quota`），Executor 主动发零速 |
| MIN-06 | 预留 → 消费 → 释放 | held 在消费时不变、释放时归还 |
| MIN-07 | 转移 → 三方核对 | 源 −q、目标 +q、总量不变 |
| MIN-08 | MARK_UNKNOWN → RECONCILE | unknown 归零，差额返还 |
| MIN-09 | 负数申请 / 超卖申请 | 均 REJECTED，held 不变 |
| MIN-10 | 账本幂等：同 operation_id 重放 | 只生效一次，第二次返回首次结果 |

**每个场景必须有数量断言**，不得只写"不应报错"（这是现有测试的已知弱点）。

---

## 8. 与现有对象的迁移映射

| 现有 | 去向 |
|---|---|
| `agents.ResourceRegistry` | **被 O4 取代**（保留类名做门面转发，避免调用点大改） |
| `risk.LeaseManager.leases` | **合并进 O4**（租约成为 reservation 的视图） |
| `risk.RiskAssessor` | 保留（纯函数），输入改为向 O4 取快照 |
| `runtime.BootAllocator` | 保留裁剪与 fail-closed 逻辑，输出改为 `RESERVE(gen=0)` |
| `agents.Orchestrator` | 成为 O1 的一部分（新增代际签发与账本调用） |
| `modules.Executor` | 成为 O2（插入 gen 与额度检查） |
| `modules.Safety` | 成为 O6（**不改**） |
| 新增 | O3 入口、O5 Resilience 主体 |

---

## 9. 未决

| # | 事项 | 影响 |
|---|---|---|
| D27 | O3 入口在第一阶段是独立模块还是 `Executor` 内部的一个字段（但语义独立） | 影响"是否会被误读为已拆分" |
| D28 | O5 Resilience 是否需要在第一阶段就有独立类 | 影响 MIN 场景数量 |
| D29 | 额度检查失败时的默认动作：发零速 vs 不发（当前 Executor 在授权丢失时发零速） | 影响安全语义 |
