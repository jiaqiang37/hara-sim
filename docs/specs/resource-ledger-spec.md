# HARA Resource Ledger 详细设计（SPEC）

> 日期：2026-11-29
> 状态：**设计稿，未实施**。基线见 `HARA-BASELINE-FREEZE.md`。
> 定位：替代现有两个互不相通的计数器（`agents.ResourceRegistry` 与 `risk.LeaseManager.leases`）。

---

## 0. 设计目标与不做什么

**做**：让"谁占了多少、还剩多少、哪些不确定"成为**可计算、可对账、可追责**的事实。

**不做**：持久化（进程结束即丢）、分布式一致性、多账本。第一代只有一个内存账本。

---

## 1. 五个量的定义与关系

### 1.1 按池拆分（避免双重扣除）

安全池与普通池**分开算**，这是唯一能同时满足"预留不可侵占"和"总量守恒"的算法。

对每种资源 `r`：

| 符号 | 含义 | 来源 |
|---|---|---|
| `T` | 总量 | 配置，不可变 |
| `R` | 安全池容量（安全预留） | 配置，不可变 |
| `P_s = R` | 安全池 | 派生 |
| `P_n = T − R` | 普通池 | 派生 |
| `held_p` | 池 p 内**已持有**（活跃预留 + 已消费未释放） | 派生 |
| `unknown_p` | 池 p 内**不确定**的量 | 派生 |
| `avail_p` | 池 p 内**可用** | 派生 |

**核心等式（每个池各自成立）**：

```
avail_p = capacity_p − held_p − unknown_p
held_p  + unknown_p ≤ capacity_p          ← 池级守恒
avail_p ≥ 0                               ← 不得超卖
```

**总量恒等式（全局）**：

```
held_s + held_n + unknown_s + unknown_n + avail_s + avail_n = T
```

**为什么 unknown 也占容量**：不确定 = 可能被占用。按"最坏情况"记账，宁可少给，不可超发。

### 1.2 held 的构成

```
held_p = Σ(active reservation.qty) + Σ(consumed 且未释放的 qty)
```

**关键**：`CONSUME` **不改变** `held`，只是把额度从"预留中"挪到"已消费"。这一条决定了"消费不会让可用量突然减少两次"。

---

## 2. Append-only 事件模型

### 2.1 结构

```python
@dataclass(frozen=True)
class Event:
    event_id: str          # 全局唯一，账本分配
    operation_id: str      # 业务意图幂等键，调用方提供
    kind: str              # RESERVE | CONSUME | RELEASE | TRANSFER | MARK_UNKNOWN | RECONCILE
    gen: int               # 发起时的 fencing 代际
    aid: str
    resource: str
    pool: str              # "safety" | "normal"
    qty: int               # 恒 > 0（RELEASE/CONSUME 的 qty 同样是正数）
    reservation_id: str | None
    target: str | None     # TRANSFER 的目标 aid
    reason: str
    at_us: int
```

规则：

1. **只追加，不修改，不删除**；
2. 每条带 `gen`，与 Fencing 联动（§4.9）；
3. **被拒绝的操作也追加**一条 `kind=REJECTED`（`reason` 说明原因），这是审计需要，但不参与派生。

### 2.2 派生状态

```
state = fold(events)   # 跳过 REJECTED；跳过 operation_id 已出现过的事件
reservation 状态、held、unknown、avail 全部由 fold 得出，不另存
```

---

## 3. 六类事件的语义

### 3.1 RESERVE（预留）

| 项 | 内容 |
|---|---|
| 权限 | **Resource Coordinator**（持有有效代际） |
| 前置 | ① `aid` 已注册；② `qty > 0`（**拒绝负数**）；③ `avail_pool ≥ qty`；④ 用途与池资格匹配；⑤ `gen` 未过期 |
| 状态变化 | 新建 `reservation(state=ACTIVE, qty)`；`held_p += qty` |
| 失败 | 追加 `REJECTED`，`held` 不变；返回 `insufficient / invalid_qty / pool_denied / stale_gen` |

### 3.2 CONSUME（消费）

| 项 | 内容 |
|---|---|
| 权限 | **Resource Executor**（本地）或受保护资源入口 |
| 前置 | ① `reservation` 存在且 `ACTIVE`；② `qty ≤ remaining`；③ `gen` 与预留创建时一致或更高且未过期 |
| 状态变化 | `reservation.consumed += qty`；`reservation.remaining -= qty`；**`held` 不变**；若 `remaining == 0` → `state=CONSUMED` |
| 失败 | 追加 `REJECTED`（`over_consume / stale_gen / no_reservation`），`held` 不变 |

### 3.3 RELEASE（释放）

| 项 | 内容 |
|---|---|
| 权限 | Executor（自己占的）/ Coordinator / 超时回收者 |
| 前置 | ① `reservation` 存在；② `qty ≤ held_by_reservation` |
| 状态变化 | `held_p -= qty`；`avail_p += qty`；若 `qty` 覆盖剩余全部 → `state=RELEASED` |
| 失败 | `REJECTED(over_release)`——**不得扣成负数**（现有 `ResourceRegistry` 的已知缺陷正是这里） |

### 3.4 TRANSFER（转移）

| 项 | 内容 |
|---|---|
| 权限 | **Coordinator** |
| 前置 | ① 源 reservation 有 `qty` 可用；② 目标 `aid` 的累计持有 + qty ≤ 其 `maximum`；③ 同 domain；④ `gen` 有效 |
| 状态变化 | **原子两步**：源 `held -= qty`（源 remaining 减少）；目标新建 reservation `held += qty`；**总 held 不变** |
| 失败 | `REJECTED`，两侧均不变（不得只做一半） |

### 3.5 MARK_UNKNOWN（标记不确定）

| 项 | 内容 |
|---|---|
| 权限 | **Resilience**（检测到不可确认）或 Coordinator |
| 前置 | ① 有依据（节点不可达 / 交付未确认 / 恢复期未对账）；② `qty ≤ held_p` |
| 状态变化 | `held_p -= qty`；`unknown_p += qty`；总量不变，**可用量不变**（因为 unknown 仍占） |
| 失败 | `REJECTED(no_basis)`——不允许"无缘无故标记" |

### 3.6 RECONCILE（对账）

| 项 | 内容 |
|---|---|
| 权限 | **Coordinator**（恢复期）或 Resilience |
| 前置 | 该 `(aid, resource)` 处于 `unknown > 0` |
| 状态变化 | `unknown_p -= q`；按确认值 `c` 重建 `held_p += c`；差额 `q − c` **返还** `avail_p += (q − c)` |
| 失败 | `REJECTED(no_unknown_to_reconcile)`；`c > q` 时拒绝（不允许凭空增加持有） |

---

## 4. 幂等性规则

| id | 谁生成 | 唯一性范围 | 作用 |
|---|---|---|---|
| `event_id` | 账本 | 全局 | 同一 `event_id` 二次写入直接拒绝（不入账） |
| `operation_id` | 调用方 | 全局 | **业务幂等键**：同一 `operation_id` 只执行一次；重复调用返回首次结果，不产生新事件 |
| `reservation_id` | 账本 | 全局 | RESERVE 时分配；后续 CONSUME/RELEASE 引用 |

三条规则：

1. **RESERVE 幂等**：同 `operation_id` 重试 → 返回已有 `reservation_id`，不新建；
2. **CONSUME/RELEASE 幂等**：同 `operation_id` 重试 → 返回首次结果，不重复扣减；
3. **跨代际重试**：若 `operation_id` 已成功但 `gen` 已过期，**不得重放**（见 §4.9），返回 `stale_gen` 而不是复用旧结果。

---

## 5. 启动分配与运行期统一核算

### 5.1 统一方法

| 来源 | 记账方式 | operation_id | gen |
|---|---|---|---|
| 启动分配（BootAllocator） | `RESERVE`，pool 按 `Budget.critical` 映射 | `boot:<boot_id>:<aid>` | `0` |
| 运行期租约（LeaseManager） | `RESERVE` + `CONSUME` + `RELEASE` | `lease:<request_id>` | `≥ 1` |

**于是"两本账"消失**：分母只有 `T / R`，两者都从同一 `avail` 里扣。

### 5.2 具体映射（示例数值见 §7 E1）

- safety：`RESERVE(12, pool=safety)` → `held_s=12`
- 其余 7 个自治体：`RESERVE(61, pool=normal)` → `held_n=61`
- 运行期：`RESERVE(5, pool=normal)` → `held_n=66`

---

## 6. UNKNOWN 的产生、保留、解除

| 阶段 | 条件 | 动作 |
|---|---|---|
| **产生** | ① 节点/入口不可达超过阈值；② 交付未确认；③ 恢复期尚未对账 | `MARK_UNKNOWN(qty)`，记 `reason` 与 `basis` |
| **保留** | 条件未消除 | 一直占 `unknown_p`，**不可被再次分配** |
| **解除** | `RECONCILE(confirmed=c)` | `unknown -= q`；`held += c`；`avail += (q − c)` |
| **超期** | 超过 `UNKNOWN_TTL`【待裁决 D20】 | 只**告警**，不自动清零（自动清零会掩盖事实） |

**原则**：UNKNOWN 只增不减，除非有对账证据。这与"记忆只增不改"同源。

---

## 7. 数值示例（五个，全部可手算）

设定：`T=100`，`R=20` → `P_s=20`，`P_n=80`。

### E1 启动 + 运行期合并核算（对应 boot1 场景）

```
① safety RESERVE 12 (pool=safety)   → held_s=12, avail_s=8,  held_n=0,  avail_n=80
② motion   RESERVE 25 (normal)      → held_n=25
③ resource RESERVE  8               → held_n=33
④ task     RESERVE  6               → held_n=39
⑤ nav      RESERVE  8               → held_n=47
⑥ perc     RESERVE 10               → held_n=57
⑦ energy   RESERVE  2               → held_n=59
⑧ diag     RESERVE  2               → held_n=61, avail_n=19
⑨ 运行期 motion RESERVE 5           → held_n=66, avail_n=14
校验：held_s+held_n = 78 ≤ T 100 ✓   P_n: 66 ≤ 80 ✓
```

**对比现有实现**：`boot.allocated=73` 与 `risk.active=37` 相加得 110 的假象，是因为两本账。本设计下同一时刻账上只有一个数：78。

### E2 CONSUME 不改变 held

```
持有：motion reservation r1 = 5（held_n=66, avail_n=14）
CONSUME(r1, 3) → r1.remaining=2, r1.consumed=3
结果：held_n 仍 = 66，avail_n 仍 = 14      ← 消费不二次扣减
再 RELEASE(r1, 5) → held_n=61, avail_n=19   ← 全部归还
```

### E3 TRANSFER 守恒

```
持有：motion r1 = 2（剩）、perception r2 = 10（held_n=66）
TRANSFER(r1 → perception, qty=2)
结果：motion r1.remaining=0；perception 新增 r3=2
      held_n 仍 = 66，avail_n 仍 = 14
三方核对：源 −2、目标 +2、全局 0
```

### E4 MARK_UNKNOWN + RECONCILE

```
初始：held_n=66, unknown_n=0, avail_n=14（motion 含 5）
分区：motion 不可达 → MARK_UNKNOWN(motion, 5)
      held_n=61, unknown_n=5, avail_n=14     ← 可用量不变（unknown 占着）
恢复：RECONCILE(motion, confirmed=3) → unknown_n=0, held_n=64, avail_n=16
      差额 2 返还（因为实际只用了 3，多标的 2 退回）
```

### E5 超卖拒绝（负例）

```
初始：held_n=79, avail_n=1
申请 RESERVE(5) → 79+5=84 > 80 → REJECTED(insufficient)
      追加 REJECTED 事件留痕；held_n 仍 79，avail_n 仍 1
另：RESERVE(-100) → qty 必须 > 0 → REJECTED(invalid_qty)
```

---

## 8. 守恒检查器（计算规则）

写进 `invariants.py` 作为新检查器（沿用现有 `Result / Violation` 框架）：

| 编号 | 规则 | 计算 |
|---|---|---|
| **C1** | 池级守恒 | 对每 `(resource, pool)`：`held + unknown ≤ capacity` |
| **C2** | 不超卖 | `avail ≥ 0` |
| **C3** | 总量恒等 | `held_s+held_n+unknown_s+unknown_n+avail_s+avail_n == T` |
| **C4** | 持有可溯源 | 每条计入 `held` 的额度必须能追到一条未终结的 `RESERVE` |
| **C5** | 代际不倒退 | 同一 `reservation` 的 `CONSUME` 的 `gen` 不得低于其 `RESERVE` 的 `gen`；且不得低于入口已接受代际（与 Fencing 联动） |
| **C6** | 幂等无重算 | 同一 `operation_id` 不得出现两条生效事件 |

**每个检查器必须配一个负控制**：故意构造违规账本（例如手工 `held += 1` 不入账），检查器必须红。否则等于没写。

---

## 9. 账本恢复与派生重建

### 9.1 重建

```
rebuild(events) -> state:
    for e in events (按 at_us, event_id 排序):
        if e.kind == REJECTED: 跳过
        if e.operation_id 已生效过: 记 replay_duplicate，跳过
        if not 前置满足(e, state):
            记 replay_anomaly(e)，跳过（不删除、不修补）
        else: 应用(e)
    输出 state + anomalies 列表
```

**关键**：重建**不修改**任何事件；异常只记录。若 `replay_anomaly` 非空 → 检查器红，人工/审查介入。

### 9.2 与"崩溃恢复"的界线（必须写清）

| 层面 | 保证 |
|---|---|
| 进程内存异常安全 | 单条 append 失败 → 该事件不入账；已入账事件不受影响 |
| **进程崩溃** | **不恢复**：事件日志是内存对象，进程结束即丢 |
| **持久化** | **无**。不得把本账本称"日志系统"或"可恢复账本" |

重放能力只在**同一进程内**、针对"投影/派生重算"有意义；它不是崩溃恢复。

---

## 10. 与现有代码的对应关系（迁移锚点）

| 现有 | 位置 | 迁移到 |
|---|---|---|
| `ResourceRegistry.request/release`（可造负数） | `agents.py` | `RESERVE` / `RELEASE`，前置强制 `qty>0`、`qty ≤ remaining` |
| `ResourceRegistry.snapshot()` | `agents.py` | `derive()` 派生视图 |
| `BootAllocator`（只写 results） | `runtime.py` | `RESERVE(gen=0, operation_id=boot:…)` |
| `LeaseManager.leases`（只 append 不扣源） | `risk.py` | `RESERVE` + `TRANSFER`（原子两步） |
| `LeaseManager.expire()` | `risk.py` | `RELEASE(reason=expired)` |
| 无 | — | `MARK_UNKNOWN` / `RECONCILE`（全新） |

---

## 11. 未决

| # | 事项 | 影响 |
|---|---|---|
| D20 | `UNKNOWN_TTL` 取值 | §6 超期告警阈值 |
| D21 | `REJECTED` 事件是否计入 records 与 trace_hash | 影响所有基线 hash；建议计入 |
| D22 | 检查器 C1–C6 是新编号还是并入现有 R2–R11 | 指令 012 未指定；本文用 C 编号以示独立 |
