# HARA 协议修订记录 014

> 日期：2026-11-29
> 范围：Resource Ledger 幂等协议、Fencing 重启语义
> 性质：**设计修订，未实施任何代码**。前置包：`docs/packages/011-013-20261129.md`

---

## 0. 本轮改了什么（一页看完）

| # | 问题 | 修订 |
|---|---|---|
| 1 | 一个 `request_id` 当整段租约生命周期的 `operation_id`，导致 CONSUME/RELEASE 被误判为重复 | 三个 ID 职责重划；**一次状态变一个 operation_id**（§1） |
| 2 | TRANSFER 原子性只靠散文描述 | 单列：一条事件承载双效应；失败只留 REJECTED（§2） |
| 3 | 守恒检查器只查"流程" | 扩到 C1–C10，C6 改为"按独立业务操作去重"（§3） |
| 4 | 同时宣称"状态全易失"与"代际永不回退" | 范围收缩：**永不回退只在单个 PRE 生命周期内**（§4） |
| 5 | 重启后行为只有零散描述 | 四对象重启状态矩阵 + 三种状态变化严格区分（§4.3/4.4） |
| 6 | Fencing 场景不成体系 | F1–F7，含 F7 明确标 `OUT_OF_SCOPE`（§4.5） |

---

## 1. 问题一：幂等键与生命周期的冲突

### 1.1 原始表现（修订前）

旧 `HARA-RESOURCE-LEDGER-SPEC.md` §5.1 的映射表：

```
运行期租约：RESERVE + CONSUME + RELEASE
    operation_id = lease:<request_id>        ← 三个动作共用一个键
```

同时 §2.2 与 §4 规定：**同一 `operation_id` 只能产生一条生效事件**。

于是必然发生：

```
RESERVE (op=lease:req-001)      → 生效
CONSUME (op=lease:req-001, 2)   → 被当作重复，丢弃
CONSUME (op=lease:req-001, 1)   → 被丢弃（合法第二次消费也没了）
RELEASE (op=lease:req-001)      → 被丢弃（永远释放不掉）
```

**后果**：额度永远占着、消费记不上、释放无效。而且**重试与合法的第二次操作无法区分**——这是协议级缺陷，不是实现 bug。

### 1.2 修改后的定义

| ID | 谁生成 | 承担 | 不承担 |
|---|---|---|---|
| `event_id` | 账本 | 事件身份，全局唯一，每条一值 | 业务幂等 |
| `operation_id` | 调用方 | **一次状态变更意图**的幂等键 | 跨动作、跨生命周期 |
| `reservation_id` | 账本（RESERVE 时） | 持有生命周期的关联锚点 | 请求幂等 |

`request_id` 降级为**业务关联标识**，不再充当生命周期级的幂等键。

### 1.3 修改后的键格式

```
lease:<request_id>:reserve
lease:<request_id>:consume:<n>      # n 由调用方单调递增
lease:<request_id>:release[:<n>]
transfer:<txid>
unknown:<aid>:<resource>:<n>
reconcile:<aid>:<resource>:<n>
```

同一租约的四个操作 = 四个键：

```
lease:req-001:reserve
lease:req-001:consume:001
lease:req-001:consume:002
lease:req-001:release
```

### 1.4 五条幂等规则（逐类事件）

| 事件 | 规则 |
|---|---|
| RESERVE | 同 ID 重试 → 返回首次结果与原 `reservation_id` |
| CONSUME | 每次独立消费独立 ID；同 ID 重试不重复扣减 |
| RELEASE | 每次独立释放独立 ID；同 ID 重试不重复释放 |
| TRANSFER | 一次转移一键；同 ID 重试返回首次结果 |
| MARK_UNKNOWN | 同一次标记重试不重复增加 UNKNOWN |
| RECONCILE | 同一次对账重试不重复释放/转移 |

附加四条硬规则：

1. 成功操作重试 → 返回首次成功结果，不重复生效；
2. 已拒绝操作重试 → 返回首次拒绝结果，不产生第二次业务效果；
3. 业务条件变了要重试 → 必须生成**新** `operation_id`；
4. 不允许换 `event_id` 绕过去重；**不允许仅凭时间戳**判断是否重复。

### 1.5 手算示例（摘自 Ledger SPEC §8）

**案例 D（旧设计必错的那个）**：

```
CONSUME (op=O2, 2)  → 生效，剩余 -2
CONSUME (op=O3, 1)  → 生效，剩余 -3
```

旧设计若把二者当重复丢弃 → 消费量停在 2，账永远对不上。
新设计：两个不同 `operation_id` → **消费总量 3**。

**案例 C（重试）**：

```
CONSUME (op=O2, 2) → 生效
CONSUME (op=O2, 2) → 重复，不扣
```

消费总量 **2**（不是 4）。

---

## 2. 问题一（续）：TRANSFER 原子性

### 2.1 修订前

只有一句"原子两步"，没有定义字段、失败形态、重试语义。

### 2.2 修订后

一条 `TRANSFER` 事件同时携带：

```
reservation_id         = 源预留
target_reservation_id  = 新建的目标预留
target                 = 目标 aid
qty                    = 转移量
```

派生层**一次性**应用两个效应：源 `remaining -= qty`、目标新建 `qty`。`held` 总量不变。

**为什么结构上不可能半笔**：半笔会破坏守恒（C1–C3 / C9），而守恒在每次 commit 前校验——半笔无法被写入。

**失败**：只追加 `REJECTED`，源与目标均不变，无 `target_reservation_id`。
**重试**：同 `operation_id` 返回首次结果，不会二次增加目标额度。

---

## 3. 守恒检查器：C1–C10

C6 的**检查对象**被重新定义：

| 版本 | 表述 | 问题 |
|---|---|---|
| 旧 | 同一 `operation_id` 不得出现两条生效事件 | 与"整段生命周期一个键"混在一起，无法区分重试与合法二次操作 |
| **新** | 同一 `operation_id` 不得出现两条生效事件，**且不得跨 `kind`**；检查单位是**独立业务操作**，不是 reservation 生命周期 | 可精确判"重试"与"新意图" |

新增四条：

| 编号 | 内容 |
|---|---|
| C7 | `event_id` 全局唯一 |
| C8 | `reservation_id` 生命周期可追溯（RESERVE → 操作* → 终结） |
| C9 | TRANSFER 前后 `Σheld` 不变；源减量 == 目标增量 |
| C10 | RECONCILE 不重复释放；`confirmed ≤ unknown` |

**没有弱化任何守恒条件**：C1–C3 原样保留，只是新增了更细的检查。

---

## 4. 问题二：Fencing 重启语义

### 4.1 原始表现（修订前）

旧设计同时写了两句话：

- 最小仿真模型 §3：`current_gen` / Executor 授权 / PRE `max_accepted_gen` / Ledger 日志**全部易失**；
- Fencing SPEC §4：入口升到 `G` 后**永不回退**。

**冲突**：PRE 重启丢掉 `max_accepted_gen` 后，"永不回退"在跨重启场景下不成立。旧设计**无法证明**"旧代际在 Coordinator / PRE 重启后仍然失效"，却容易让人以为证明了。

### 4.2 修订：范围收缩

| 可声称 | 不可声称（`OUT_OF_SCOPE`） |
|---|---|
| 运行期签发 / 安装 / 单调递增 | `coordinator_restart`：重启后代际连续 |
| PRE 装新代际后拒旧代际 | `dual_restart`：Coordinator 与 PRE 同时重启 |
| Executor 重启 `NO_AUTH` | `pre_state_loss`：PRE 丢状态后旧代际永不复活 |
| Executor 未取授权前不执行 | `crash_recovery`：真正的持久化崩溃恢复 |
| PRE 重启 `UNINIT` 且 fail-closed | `distributed_fencing`：分布式全局围栏 |

**一句话**：本阶段 Fencing 的保证是**单个 PRE 生命周期内的单调性**，不是跨重启的持久保证。

### 4.3 重启状态矩阵

| 对象 | 重启后 | 允许 | 禁止 |
|---|---|---|---|
| Executor | `NO_AUTH` | 重新取当前 gen | 用重启前缓存的 Token |
| PRE | `UNINIT` | 等待 `INSTALL` | 未初始化时接受任何操作 |
| Coordinator | 本阶段不验证 | 运行期签发 | 宣称重启后连续 |
| Ledger | 空白新实例 | 新周期内记录 | 宣称能恢复旧账本 |

### 4.4 三种状态变化必须分开命名

| 做法 | 准确说法 | 禁止说法 |
|---|---|---|
| `reset_module()` | 模块状态重置 | "崩溃恢复" |
| 冻结/解冻 | 模拟失联 | "进程退出" |
| 进程退出再启动 | 真正的崩溃（无恢复） | "可恢复重启" |

**两条禁令**：
1. 不得把 `reset_module()` 描述成完整崩溃恢复；
2. 不得把 Executor 的 `NO_AUTH` 扩大解释为 Coordinator/PRE 的跨重启保证。

### 4.5 场景 F1–F7

| 编号 | 场景 | 关键断言 |
|---|---|---|
| F1 | 正常代际升级 | `confirmed==5` 且 `max_accepted==5` |
| F2 | 部分入口未 ACK | 状态 == `PARTIAL`，missing 非空 |
| F3 | 已装入口拒旧代际 | 拒绝且下发次数 0 |
| F4 | Executor 重启 | 取到 gen 前下发 0 |
| F5 | PRE 重启 `UNINIT` | UNINIT 期间接受 0 |
| F6 | PRE 重装后恢复 | 首个被接受操作 gen == 5 |
| F7 | Coordinator 重启连续性 | 标 `OUT_OF_SCOPE`，**检查器跳过而非 PASS** |

---

## 5. 修改前后对照（速查）

| 项 | 修订前 | 修订后 |
|---|---|---|
| 租约幂等键 | `lease:<request_id>`（一个键管三个动作） | `lease:<request_id>:<action>[:<n>]`（一动作一键） |
| `request_id` 角色 | 幂等键 | 业务关联标识 |
| TRANSFER | "原子两步"（无定义） | 单事件双效应 + 失败只留 REJECTED + 重试幂等 |
| C6 检查单位 | 模糊（易与生命周期混淆） | 明确为**独立业务操作** |
| 检查器数量 | C1–C6 | C1–C10 |
| 代际单调性范围 | 无限定（暗示跨重启） | **单个 PRE 生命周期内** |
| 重启行为 | 零散描述 | 四对象矩阵 + 三种状态变化区分 |
| Fencing 场景 | 无编号 | F1–F7，F7 标 `OUT_OF_SCOPE` |

---

## 6. 尚未解决的边界

| # | 边界 | 说明 |
|---|---|---|
| 1 | `operation_id` 的 `<n>` 序号由谁维护 | D30：调用方维护则需自律；账本代生成则需额外接口 |
| 2 | 同 ID 不同 qty 的语义 | D31：`id_conflict` 还是新意图 |
| 3 | PRE 重启后的重装方向 | D32：推还是拉，决定 `UNINIT` 持续多久 |
| 4 | 跨重启 Fencing | D33：需要"可信启动世代"，本阶段不做 |
| 5 | Coordinator 重启连续性 | `OUT_OF_SCOPE`，本阶段无证据 |
| 6 | 持久化 | 仍然没有；不得把内存日志叫"可恢复日志" |

---

## 7. 本轮没有做的事（明确声明）

| 未做 | 说明 |
|---|---|
| 未修改任何源代码 | `hara_sim/**` 零改动 |
| 未修改测试 | `tests/run_tests.py` 未动（仍 50 条） |
| 未修改场景 | `scenarios/**` 32 个未动 |
| 未修改 `features.json` | 未动 |
| 未新增依赖 | 无 `requirements.txt` 变更 |
| 未实现 Ledger / Fencing / Resilience | 全部仍是设计 |
| 未引入持久化 | 无 |
| 未顺手解决 D1/D2/D6/D9/D17–D19 | 原样保留（见 `HARA-DESIGN-CONFLICTS.md` §0） |
| 未夸大第一阶段能力 | 明确标 `OUT_OF_SCOPE` 五项 |

---

## 8. 验收自查（对应指令 §六 的九条）

| 验收点 | 结果 | 位置 |
|---|---|---|
| 同一租约的 RESERVE/CONSUME/RELEASE 能否有不同 `operation_id` | ✅ 能，格式明确 | Ledger §4.3 |
| 相同操作重试是否严格幂等 | ✅ 六类事件逐类定义 | Ledger §5 |
| 不同操作是否不会被误去重 | ✅ 案例 D | Ledger §8 |
| TRANSFER 是否真正原子 | ✅ 单事件双效应，失败无半笔 | Ledger §6 |
| 账本事件是否满足守恒 | ✅ C1–C10，C6 重定义 | Ledger §9 |
| PRE 重启是否 fail-closed | ✅ `UNINIT` 拒绝一切 | Fencing §3.3 / F5 |
| Executor 重启是否 fail-closed | ✅ `NO_AUTH` 不执行 | Fencing §3.3 / F4 |
| 是否承认 Coordinator 重启连续性未验证 | ✅ `OUT_OF_SCOPE:coordinator_restart` | Fencing §3.2 / F7 |
| 是否没有夸大第一阶段保证 | ✅ 五项禁令 + 边界表 | Fencing §9 |
