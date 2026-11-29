# HARA Resource Ledger 详细设计（SPEC）

> 日期：2026-11-29（**014 修订**）
> 状态：**设计稿，未实施**。基线见 `HARA-BASELINE-FREEZE.md`。
> 定位：取代现有两个互不相通的计数器（`agents.ResourceRegistry` 与 `risk.LeaseManager.leases`）。

**014 修订摘要**：修复"一个 `request_id` 当整段生命周期幂等键"的冲突——三个 ID 职责重新划分（§4），TRANSFER 原子性单列（§6），新增五个手算案例（§8），守恒检查器扩到 C1–C10（§9）。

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
    event_id: str          # 账本生成，全局唯一，仅标识"这条记录"
    operation_id: str      # 调用方生成，标识"一次业务状态变更意图"
    kind: str              # RESERVE | CONSUME | RELEASE | TRANSFER | MARK_UNKNOWN | RECONCILE | REJECTED
    gen: int               # 发起时的 fencing 代际
    aid: str
    resource: str
    pool: str              # "safety" | "normal"
    qty: int               # 恒 > 0
    reservation_id: str | None
    target: str | None          # TRANSFER 的目标 aid
    target_reservation_id: str | None  # TRANSFER 新建的目标预留
    reason: str
    at_us: int
```

规则：

1. **只追加，不修改，不删除**；
2. 每条带 `gen`，与 Fencing 联动；
3. **被拒绝的操作也追加**一条 `kind=REJECTED`（`reason` 说明原因），这是审计需要，但不参与派生。

### 2.2 派生状态

```
state = fold(events)   # 跳过 REJECTED；按 operation_id 去重（见 §4）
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
| 状态变化 | `held_p -= qty`；`avail_p += qty`；若覆盖剩余全部 → `state=RELEASED` |
| 失败 | `REJECTED(over_release)`——**不得扣成负数** |

### 3.4 TRANSFER（转移）

**语义见 §6（原子性单列）。** 摘要：一次转移是**一条事件**，携带源减与目标增两个效应，由派生层一次性应用。

### 3.5 MARK_UNKNOWN（标记不确定）

| 项 | 内容 |
|---|---|
| 权限 | **Resilience**（检测到不可确认）或 Coordinator |
| 前置 | ① 有依据（节点不可达 / 交付未确认 / 恢复期未对账）；② `qty ≤ held_p` |
| 状态变化 | `held_p -= qty`；`unknown_p += qty`；总量不变，**可用量不变** |
| 失败 | `REJECTED(no_basis)` |

### 3.6 RECONCILE（对账）

| 项 | 内容 |
|---|---|
| 权限 | **Coordinator**（恢复期）或 Resilience |
| 前置 | 该 `(aid, resource)` 处于 `unknown > 0`；`confirmed ≤ unknown` |
| 状态变化 | `unknown_p -= q`；`held_p += c`；差额 `q − c` **返还** `avail_p += (q − c)` |
| 失败 | `REJECTED(no_unknown_to_reconcile)`；`c > q` 拒绝 |

---

## 4. 三个 ID 的职责（014 修订核心）

### 4.1 定义

| ID | 谁生成 | 唯一性 | 承担什么 | **不承担什么** |
|---|---|---|---|---|
| `event_id` | 账本 | 全局唯一，每条一值 | **事件身份**（这条记录是谁） | ❌ 不承担业务幂等 |
| `operation_id` | 调用方 | 业务域内唯一 | **一次状态变更意图**的幂等键 | ❌ 不跨越不同动作；❌ 不覆盖整段生命周期 |
| `reservation_id` | 账本（RESERVE 时） | 全局唯一 | **一段持有生命周期的**关联锚点 | ❌ 不是 operation_id；❌ 不承担请求幂等 |

`request_id` 保留为**业务关联标识**（"这是哪个业务请求触发的"），但**不再**被当作整段租约的唯一 `operation_id`。

### 4.2 旧设计与冲突（原问题记录）

旧规范 §5.1 把运行期租约的三个动作全部映射到同一个键：

```
RESERVE / CONSUME / RELEASE  →  operation_id = lease:<request_id>
```

同时 §2.2 与 §4 又规定"同一 `operation_id` 只能产生一条生效事件"。

**冲突**：第二次 `CONSUME` 会被当作重复请求丢弃；`RELEASE` 直接失效；重试与"合法的第二次消费"无法区分。

### 4.3 新约定：一次动作一个键

`operation_id` 必须**一次状态变一个**，格式约定：

```
lease:<request_id>:reserve                       # 建预留
lease:<request_id>:consume:<n>                   # 第 n 次消耗（n 由调用方单调递增）
lease:<request_id>:release[:<n>]                 # 释放（同租约多次释放时带 n）
transfer:<txid>                                  # 一次转移
unknown:<aid>:<resource>:<n>                     # 一次 UNKNOWN 标记
reconcile:<aid>:<resource>:<n>                   # 一次对账
```

示例（同一个租约，四个不同操作）：

```
lease:req-001:reserve
lease:req-001:consume:001
lease:req-001:consume:002
lease:req-001:release
```

四条是**四个不同的业务操作**，各自幂等；彼此不得互相去重。

### 4.4 四条硬规则

1. **重试复用**：同一次操作重试，必须用**原** `operation_id`（不得新生成）。
2. **新意图新键**：业务条件变了要重试，必须生成**新** `operation_id`。
3. **不跨动作**：同一 `operation_id` 不得用于不同类型的业务动作（同键不同 kind → 拒绝并记 `id_conflict`）。
4. **不得绕过**：不允许通过更换 `event_id` 绕过 `operation_id` 去重；**不允许仅凭时间戳**判断两个事件是否重复。

---

## 5. 每类事件的幂等规则

| 事件 | 幂等规则 |
|---|---|
| **RESERVE** | 相同 `operation_id` 重试 → 返回**首次结果与原 `reservation_id`**，不新建预留 |
| **CONSUME** | 每次独立消耗用**独立** `operation_id`；相同 ID 重试 → 不重复扣减，返回首次结果 |
| **RELEASE** | 每次独立释放用**独立** `operation_id`；相同 ID 重试 → 不重复释放 |
| **TRANSFER** | 一次转移是一个原子业务操作；相同 ID 重试 → 不重复转移，返回首次结果 |
| **MARK_UNKNOWN** | 同一次标记重试 → 不重复增加 UNKNOWN |
| **RECONCILE** | 同一次对账重试 → 不重复释放/转移数量 |

补充三条：

1. **成功操作重试**：返回首次成功结果，不重复生效。
2. **已拒绝操作重试**：返回首次拒绝结果，不产生第二次业务效果（`REJECTED` 记录也只留一条）。
3. **不同动作不得共键**：若检测到同一 `operation_id` 首次是 RESERVE、再次却标为 CONSUME → `REJECTED(id_conflict)`。

---

## 6. TRANSFER 原子性（单列）

### 6.1 禁止出现的四种形态

| 形态 | 是否允许 |
|---|---|
| 源已扣、目标未增 | ❌ 半笔 |
| 目标已增、源未扣 | ❌ 半笔（凭空造额度） |
| 中途失败留下半笔 | ❌ |
| 重试后目标额度翻倍 | ❌ 重复增加 |

### 6.2 设计：一条事件承载两个效应

```python
TRANSFER 事件字段：
    kind = "TRANSFER"
    operation_id = "transfer:<txid>"        # 一转移一键
    aid = <源 aid>
    target = <目标 aid>
    reservation_id = <源 reservation_id>    # 源侧
    target_reservation_id = <新建的目标 reservation_id>   # 目标侧
    qty = <转移数量>
```

派生层对这条事件**一次性**执行两个效应：

```
源：reservation.remaining -= qty        （held 不变，只是换 owner）
目标：新建 reservation(qty)，held 不变
```

**为什么这样天然原子**：半边状态会**破坏守恒**（总量变），而守恒是每次 commit 前校验的（C1–C3）。因此"只做一半"在结构上无法通过校验，不可能被写入。

### 6.3 失败与重试

| 情形 | 结果 |
|---|---|
| 任一前置不满足 | 追加 `REJECTED`；源、目标**均不变**；无 `target_reservation_id` |
| 成功 | 一条 `TRANSFER`；源减、目标增**同时**生效 |
| 重试（同 `operation_id`） | 返回首次结果；**不新建**目标预留 |

**注意**：`target_reservation_id` 在失败时不存在，所以"重试找不到目标预留"不是错误——它由 `operation_id` 去重保证不会二次转移。

---

## 7. 启动分配与运行期统一核算

### 7.1 统一方法

| 来源 | 记账方式 | operation_id | gen |
|---|---|---|---|
| 启动分配（BootAllocator） | `RESERVE`，pool 按 `Budget.critical` 映射 | `boot:<boot_id>:<aid>` | `0` |
| 运行期租约（LeaseManager） | `RESERVE` + `CONSUME:n` + `RELEASE` | `lease:<request_id>:<action>[:<n>]` | `≥ 1` |

**于是"两本账"消失**：分母只有 `T / R`，两者都从同一 `avail` 里扣。

### 7.2 具体映射

- safety：`RESERVE(12, pool=safety)` → `held_s=12`
- 其余 7 个自治体：`RESERVE(61, pool=normal)` → `held_n=61`
- 运行期：`RESERVE(5, pool=normal)` → `held_n=66`

---

## 8. 手算案例（014 新增，全部可逐步核对）

设定：`T=100`，`R=20` → `P_s=20`，`P_n=80`。

### 案例 A：正常租约全生命周期

```
RESERVE (op=lease:R1:reserve, 5)   → r1.qty=5, remaining=5, held_n=5,  avail_n=75
CONSUME (op=lease:R1:consume:001, 2) → r1.consumed=2, remaining=3, held_n=5（不变）
CONSUME (op=lease:R1:consume:002, 1) → r1.consumed=3, remaining=2, held_n=5
RELEASE (op=lease:R1:release, 2)     → r1 state=RELEASED, held_n=0, avail_n=80
```

验证：预留 5 ✓；消费 3 ✓；释放 2 ✓；结束 `held` 归零 ✓。

### 案例 B：RESERVE 重试

```
RESERVE (op=O1, 5) → 生效，得到 r1
RESERVE (op=O1, 5) → 重复：返回首次结果，**不新建**，不产生第二条生效事件
```

结果：只有一条预留，`held_n=5`（不是 10）。

### 案例 C：CONSUME 重试

```
CONSUME (op=O2, 2) → 生效，r1.consumed=2
CONSUME (op=O2, 2) → 重复：不重复扣减
```

结果：消费总量 **2**（不是 4），`remaining` 只减一次。

### 案例 D：两次独立消费（不得被误去重）

```
CONSUME (op=O2, 2) → 生效
CONSUME (op=O3, 1) → 生效（不同 operation_id）
```

结果：消费总量 **3**，`remaining` 减 3。**若把二者当重复丢弃，就是旧设计的 bug。**

### 案例 E：TRANSFER 成功重试与失败

```
① 成功：
   motion r1.remaining=5
   TRANSFER (op=transfer:X1, source=r1, target=perception, qty=3)
   → r1.remaining=2；perception 新建 r2=3
   → held_n 不变（例如 66），avail_n 不变（14）
   重试 (op=transfer:X1) → 返回首次结果，perception 仍是 3（不是 6）

② 失败：
   TRANSFER (op=transfer:X2, source=r1, target=perception, qty=9)  # 源只剩 2
   → REJECTED(insufficient)
   → r1.remaining 仍 2；perception 无新预留；无半笔
```

---

## 9. 守恒检查器（C1–C10）

| 编号 | 规则 | 计算 | 负控制（必须红） |
|---|---|---|---|
| **C1** | 池级守恒 | 每 `(resource,pool)`：`held + unknown ≤ capacity` | 手工把 held 加 1 不入账 |
| **C2** | 不超卖 | `avail ≥ 0` | 手工多批 1 额度 |
| **C3** | 总量恒等 | `held_s+held_n+unknown_s+unknown_n+avail_s+avail_n == T` | 手工删一条 RELEASE |
| **C4** | 持有可溯源 | 每条计入 `held` 的额度可追到一条未终结 `RESERVE` | 手工写一条无 RESERVE 的 CONSUME |
| **C5** | 代际不倒退 | 同一 `reservation` 的 `CONSUME.gen` ≥ 其 `RESERVE.gen` | 用旧 gen 的 CONSUME |
| **C6（修订）** | **按操作去重**：同一 `operation_id` 不得出现两条**生效**事件**且**同一 `operation_id` 不得跨 `kind` | 以"独立业务操作"为单位，**不是**整段 reservation 生命周期 | 用同一 op 发两次 CONSUME；或用同一 op 发 RESERVE 再发 RELEASE |
| **C7（新增）** | `event_id` 全局唯一 | 集合去重 | 复制一条事件、改内容不改 id |
| **C8（新增）** | `reservation_id` 生命周期可追溯 | 每个 reservation 的事件链：RESERVE → (CONSUME\|TRANSFER\|MARK_UNKNOWN)* → (RELEASE\|CONSUMED) | 构造孤儿 CONSUME（无对应 RESERVE） |
| **C9（新增）** | TRANSFER 守恒 | 转移前后 `Σheld` 不变；源减量 == 目标增量 | 只加不减（历史 bug 的复现） |
| **C10（新增）** | RECONCILE 不重复释放 | 同一 `(aid,resource)` 的 `unknown` 之和不被重复抵扣；`confirmed ≤ unknown` | 对同一 unknown 对账两次 |

**C6 的准确表述（014 修订）**：

> C6 检查对象是**一次独立业务操作**，不是整段 reservation 生命周期。
> 同一 `operation_id` 允许出现在**不同预留**上吗？不允许——它是"一次意图"，跨预留说明键复用。

**检查时机**：每次 commit 前（C1/C2/C3/C9）+ 全量扫描（C4–C8、C10）。

---

## 10. 账本恢复与派生重建

```
rebuild(events) -> state:
    for e in events (按 at_us, event_id 排序):
        if e.kind == REJECTED: 跳过
        if e.operation_id 已生效过: 记 replay_duplicate，跳过
        if not 前置满足(e, state): 记 replay_anomaly(e)，跳过（不删除、不修补）
        else: 应用(e)
    输出 state + anomalies 列表
```

**与"崩溃恢复"的界线**：

| 层面 | 保证 |
|---|---|
| 进程内存异常安全 | 单条 append 失败 → 该事件不入账；已入账不受影响 |
| **进程崩溃** | **不恢复**：事件日志是内存对象，进程结束即丢 |
| **持久化** | **无**。不得称本账本为"日志系统"或"可恢复账本" |

---

## 11. 与现有代码的对应（迁移锚点）

| 现有 | 位置 | 迁移到 |
|---|---|---|
| `ResourceRegistry.request/release`（可造负数） | `agents.py` | `RESERVE` / `RELEASE`，前置强制 `qty>0`、`qty ≤ remaining` |
| `ResourceRegistry.snapshot()` | `agents.py` | `derive()` |
| `BootAllocator`（只写 results） | `runtime.py` | `RESERVE(gen=0, op=boot:…)` |
| `LeaseManager.leases`（只 append 不扣源） | `risk.py` | `RESERVE` + `TRANSFER`（单事件双效应） |
| `LeaseManager.expire()` | `risk.py` | `RELEASE(reason=expired)` |
| 无 | — | `MARK_UNKNOWN` / `RECONCILE` |

---

## 12. 未决

| # | 事项 | 影响 |
|---|---|---|
| D20 | `UNKNOWN_TTL` 取值 | §3.5 超期告警阈值 |
| D21 | `REJECTED` 事件是否计入 records 与 trace_hash | 影响所有基线 hash |
| D22 | C1–C10 是新编号还是并入现有 R2–R11 | 编号体系待定 |
| **D30** | `operation_id` 的 `<n>` 计数器由谁维护（调用方 or 账本代生成） | 影响 CONSUME 序号的单调性保证 |
| **D31** | 同 `operation_id` 但参数不同（qty 变了）时的语义：视为 id_conflict 还是"新意图" | 影响 C6 判定 |
