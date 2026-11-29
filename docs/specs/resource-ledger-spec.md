# HARA Resource Ledger 详细设计（SPEC）

> 日期：2026-11-29（**015 修订**）
> 状态：**设计稿，未实施**。基线见 `HARA-BASELINE-FREEZE.md`。
> 定位：取代现有两个互不相通的计数器（`agents.ResourceRegistry` 与 `risk.LeaseManager.leases`）。

**015 修订摘要**：014 的"held = 活跃预留 + 已消费未释放"是错的——它让"消费不减少 held"，而案例 A 又声称 held 归零，自相矛盾。015 引入**资源类型二分**（消耗型 / 占用型），重新推导九个量、事件状态转换表、案例与 C1–C13 检查器。

---

## 1. 014 的错误（保留记录，不删）

### 1.1 原定义

> `held_p = Σ(active reservation.qty) + Σ(consumed 且未释放的 qty)`

### 1.2 原案例 A

```text
RESERVE 5 → CONSUME 2 → CONSUME 1 → RELEASE 2
声称：消费 3、释放 2、held 归零
```

### 1.3 为什么不成立

按原定义，消费的 3 一直算在 held 里，释放 2 只减 2 → `held = 3 ≠ 0`。

**案例与定义互相矛盾**，不是笔误：根子在于**用一个 held 同时表达"还没用完的预留"和"已经花掉的额度"**，而这两者在语义上根本不是同一类东西。

**015 的处理**：不修改案例数字，重定义模型。

---

## 2. 资源类型二分（015 核心）

### 2.1 两类语义

| | **消耗型 Consumable** | **占用型 Occupancy** |
|---|---|---|
| 典型资源 | 一次性执行预算、通信额度、每窗口 CPU 时间 | 并发槽位、RAM 分配、持续占用的通道 |
| CONSUME 的含义 | **花掉**：额度永久离开系统 | **激活占用**：额度仍被占着，可归还 |
| 花掉后能否回来 | ❌ 永不回到 available | ✅ RELEASE 时回到 available |
| held 的构成 | 只有 `reserved` | `reserved + occupied` |

### 2.2 HARA 第一阶段的实际资源归类

| 资源 | 归类 | 理由 |
|---|---|---|
| `cpu`（每窗口算力配额） | **消耗型** | 本窗口用掉的算力不会回来，下窗口重置 |
| `bus`（每窗口字节配额） | **消耗型** | 字节发出去就没了，窗口结束重置 |
| `ram` | **占用型** | 分配期间一直占着，释放才回来 |
| `slot`（并发执行槽） | **占用型** | 典型占位语义 |

**第一阶段只实现 cpu / bus（消耗型）**；`ram`/`slot` 的字段与公式先定义，标记 `NOT_IMPLEMENTED_PHASE1`。

### 2.3 为什么不做成两本账

两类资源共用**同一套事件与同一本账**，只在**派生公式**上按 `class` 分支。理由：

- 两本账会重演"启动/运行期两本账"的老问题（可加总超容量）；
- 事件的**意图**（预留、用掉、释放、转移）是同一套，差异只在"用掉之后还算不算持有"。

**但不得为了统一 API 强行统一语义**：`RELEASE` 必须显式声明释放的是哪一段（§4.3），`CONSUME` 在两类下的效果**不同且必须写明**。

---

## 3. 九个量（重新定义）

设资源 `r`，其所属池为 `p`（safety / normal），池容量 `capacity_p`。

| 量 | 类型 | 定义 | 说明 |
|---|---|---|---|
| `total` | 配置 | `T` | 总量，不可变 |
| `reserved` | 派生 | Σ 活跃预留的 `remaining` | 已批但未用/未激活 |
| `consumed` | 派生 | Σ 已花掉的量（**仅消耗型**） | 永久离开，永不回流 |
| `occupied` | 派生 | Σ 已激活占用的量（**仅占用型**） | 仍在占用，可归还 |
| `unknown` | 派生 | Σ 被标记不确定的量 | **仍占容量**，不可分配 |
| `available` | 派生 | `capacity_p − reserved − consumed − occupied − unknown` | 可分配 |
| `held` | 派生 | 消耗型：`reserved`；占用型：`reserved + occupied` | **不包含 consumed** |
| `reservation_remaining` | 派生 | 单条预留的 `qty − consumed_from_it − released_from_it` | 逐条 |
| `reservation_status` | 派生 | `ACTIVE / PARTIALLY_USED / EXHAUSTED / RELEASED / UNKNOWN` | 逐条 |

### 3.1 三条互斥规则

1. **同一份额度不得同时计入两个状态**：`reserved / consumed / occupied / unknown` 互斥（事件把它们在四者之间搬运）。
2. **`consumed` 永不回到 `available`**（消耗型的核心约束）。
3. **仍在占用的资源不得提前 `RELEASE`**：占用型的 `occupied` 必须先 `DEACTIVATE`（或 `RELEASE(from=occupied)` 且声明终止占用）才回 available。

### 3.2 守恒等式（分类型）

**消耗型**：

```
capacity = available + reserved + consumed + unknown
```

**占用型**：

```
capacity = available + reserved + occupied + unknown
```

**两者都不含"held"**——`held` 是给人看的派生量，不是守恒项。

---

## 4. 事件状态转换（逐项）

通用字段：

```python
@dataclass(frozen=True)
class Event:
    event_id: str          # 账本生成
    operation_id: str      # 调用方生成（§7）
    fingerprint: str       # 请求指纹（§7.3）
    kind: str              # RESERVE|CONSUME|RELEASE|TRANSFER|MARK_UNKNOWN|RECONCILE|REJECTED
    gen: int
    aid: str
    resource: str
    pool: str
    qty: int               # > 0
    reservation_id: str | None
    from_bucket: str | None   # RELEASE 用："reserved" | "occupied"
    target: str | None
    target_reservation_id: str | None
    reason: str
    at_us: int
```

### 4.1 RESERVE

| 项 | 内容 |
|---|---|
| 前置状态 | `aid` 已注册；`qty > 0`；`available_p ≥ qty`；池资格匹配；`gen` 未过期 |
| 数量变化 | `available -= qty`；`reserved += qty` |
| reservation | 新建，`status=ACTIVE`，`remaining=qty` |
| 幂等 | 同 `operation_id` + 同指纹 → 返回首次结果与原 `reservation_id`，不新建 |
| 拒绝条件 | 超额 / 负数 / 池不符 / gen 过期 / 指纹冲突 |
| 失败结果 | 追加 `REJECTED`，账本无业务效果 |
| trace | `ledger.reserve.reject/accept`, reservation_id, qty, available_before/after |

### 4.2 CONSUME

| 项 | 消耗型 | 占用型 |
|---|---|---|
| 前置 | `reservation.status ∈ {ACTIVE, PARTIALLY_USED}`；`qty ≤ remaining`；gen 有效 | 同左 |
| 数量变化 | `reserved -= qty`；**`consumed += qty`** | `reserved -= qty`；**`occupied += qty`** |
| reservation | `remaining -= qty`；`status → PARTIALLY_USED / EXHAUSTED` | 同左，另记 `occupied_qty` |
| 幂等 | 同 op + 同指纹 → 不重复扣减 | 同左 |
| 拒绝 | 超剩余 / 无预留 / gen 过期 / 指纹冲突 | 同左 |
| 失败 | 只追加 `REJECTED` | 同左 |
| trace | `ledger.consume`, qty, bucket_before/after | 同左，标 `activated` |

**为什么仍用 CONSUME 而不是新增 ACTIVATE**：事件意图都是"把预留转成在用"，差异在派生；新增事件类型会让每种资源都要判两套类型。**代价**是必须在事件里带上资源类别（由 `resource → class` 配置查出），并在 trace 里写明 `consumed` 还是 `occupied`。

### 4.3 RELEASE（必须显式声明来源）

| 项 | 内容 |
|---|---|
| 前置 | `reservation` 存在；`from_bucket` 必填且合法：消耗型只能 `reserved`，占用型可 `reserved` 或 `occupied`；`qty ≤ 该桶中属于该预留的量` |
| 数量变化 | `from_bucket` 减 `qty`；`available += qty` |
| reservation | `remaining -= qty`（若从 reserved 释放）；若 `remaining == 0` 且无 occupied → `RELEASED` |
| 幂等 | 同 op + 同指纹 → 不重复释放 |
| 拒绝 | `from_bucket` 缺失/非法、超量、把 `consumed` 当来源、把仍在占用的量提前释放而没有声明终止（**对占用型，从 `occupied` 释放即视为终止占用**，需在 reason 写明） |
| trace | `ledger.release`, from_bucket, qty, available_before/after |

**禁止的模糊写法**："释放剩余资源"——必须写清 `from_bucket` 与 `qty`。

### 4.4 TRANSFER

| 项 | 内容 |
|---|---|
| 前置 | 源预留有可转移量（消耗型：`reserved`；占用型：`reserved` 或 `occupied` 需声明）；目标有 `maximum` 余量；同 domain；gen 有效 |
| 数量变化 | 源侧减、目标侧增，**一条事件承载双效应**；`Σheld` 不变 |
| reservation | 源 `remaining -= qty`；目标新建预留（同 class） |
| 幂等 | 同 `operation_id` + 同指纹 → 返回首次 `target_reservation_id`，不二次转移 |
| 拒绝 | 源不足 / 目标超 maximum / 跨 domain / 指纹冲突 |
| 失败 | 只追加 `REJECTED`，两侧均不变 |
| trace | `ledger.transfer`, source_res, target_res, qty |

### 4.5 MARK_UNKNOWN

| 项 | 内容 |
|---|---|
| 前置 | 有依据（回执丢失 / 不可达 / 未确认）；`qty ≤ 该预留当前 bucket 量` |
| 数量变化 | 来源桶（`reserved` 或 `occupied`）减 `qty`；**`unknown += qty`** |
| reservation | `status = UNKNOWN`（该笔预留整体转不确定） |
| 幂等 | 同 op + 同指纹 → 不重复增加 |
| 拒绝 | 无依据 / 超量 |
| 关键 | **unknown 不得自动变 available**（§6） |

### 4.6 RECONCILE

| 项 | 内容 |
|---|---|
| 前置 | 该 `(aid, resource)` 有 `unknown > 0`；`confirmed ≤ unknown` |
| 数量变化 | `unknown -= q`；消耗型：`consumed += c`；占用型：`occupied += c`；**差额 `q − c` 回 `available`** |
| reservation | `UNKNOWN → ACTIVE`（若 c>0）或 `RELEASED`（若 c=0） |
| 幂等 | 同 op + 同指纹 → 不重复释放/记账 |
| 拒绝 | `c > q` / 无 unknown 可对 |
| trace | `ledger.reconcile`, q, confirmed, returned |

---

## 5. 案例（重写）

设定 `P_n = 80`（`T=100, R=20`），初始 `available=80, reserved=0, consumed=0, occupied=0, unknown=0`。

### 5.1 历史错误案例（保留）

```text
RESERVE 5 / CONSUME 2 / CONSUME 1 / RELEASE 2
014 声称 held=0
```

**014 的定义下 held = reserved + consumed = 0 + 3 = 3**，与声称不符。原因见 §1.3。

### 5.2 示例 A：消耗型（新，逐步推演）

| 步 | 事件 | available | reserved | consumed | unknown | held | reservation |
|---|---|---|---|---|---|---|---|
| 0 | — | 80 | 0 | 0 | 0 | 0 | — |
| 1 | RESERVE 5 | 75 | 5 | 0 | 0 | 5 | ACTIVE, remaining=5 |
| 2 | CONSUME 2 | 75 | 3 | 2 | 0 | 3 | PARTIALLY_USED, remaining=3 |
| 3 | CONSUME 1 | 75 | 2 | 3 | 0 | 2 | PARTIALLY_USED, remaining=2 |
| 4 | RELEASE(from=reserved) 2 | 77 | 0 | 3 | 0 | 0 | RELEASED |

**最终**：实际消耗 **3**（永不回流）；剩余预留 **0**；可用恢复到 **77**；`held`（消耗型定义 = reserved）= **0** ✓；守恒：`77 + 0 + 3 + 0 = 80` ✓

**与 014 的差别**：不是改了数字，而是明确了 `consumed` 不计入 `held` 也不回到 `available`——所以"held 归零"与"消费不可逆"可以同时成立。

### 5.3 示例 B：占用型（新）

```text
RESERVE 5 / CONSUME(激活) 3 / RELEASE(from=occupied) 2
```

| 步 | 事件 | available | reserved | occupied | held | reservation |
|---|---|---|---|---|---|---|
| 0 | — | 80 | 0 | 0 | 0 | — |
| 1 | RESERVE 5 | 75 | 5 | 0 | 5 | ACTIVE, remaining=5 |
| 2 | CONSUME 3 | 75 | 2 | 3 | 5 | PARTIALLY_USED, remaining=2, occupied=3 |
| 3 | RELEASE(from=occupied) 2 | 77 | 2 | 1 | 3 | remaining=2, occupied=1 |

**最终**：预留 2、占用 1、释放 2；`available=77`；`held = 2+1 = 3`；守恒：`77 + 2 + 0(consumed) + 1 + 0 = 80` ✓

**对比**：同样三步，消耗型的 held 是 0，占用型是 3。**这就是为什么不能用一个 held 定义套两类资源。**

### 5.4 示例 C：UNKNOWN + RECONCILE

| 步 | 事件 | available | reserved | consumed | unknown |
|---|---|---|---|---|---|
| 0 | RESERVE 5 | 75 | 5 | 0 | 0 |
| 1 | CONSUME 2 | 75 | 3 | 2 | 0 |
| 2 | 回执丢失 → MARK_UNKNOWN 3 | 75 | 0 | 2 | 3 |
| 3 | RECONCILE(q=3, confirmed=2) | **76** | 0 | **4** | 0 |

**第 3 步解释**：`unknown 3` 清空；确认消耗 2（`consumed 2→4`）；差额 1 回 `available (75→76)`。
守恒：`76 + 0 + 4 + 0 = 80` ✓

---

## 6. UNKNOWN / RECONCILE 的六种边界（015 重点）

| # | 场景 | 处理 | 关键约束 |
|---|---|---|---|
| 1 | Executor 已提交，回执丢失 | `MARK_UNKNOWN(qty)` 从来源桶移入 unknown | 不得直接当"已消费"或"已释放" |
| 2 | Coordinator 不知是否消耗 | 同上 | 保持保守 |
| 3 | 实际仍在执行，账本未确认 | unknown 保持 | **不得**自动转 available |
| 4 | Executor 重连提供执行记录 | `RECONCILE(confirmed=c)` | `c ≤ q`；差额才回 available |
| 5 | RECONCILE 重复提交 | 同 op + 同指纹 → 返回首次 | 不得二次释放 |
| 6 | RECONCILE 与新 CONSUME/RELEASE 并发 | 单线程顺序化；RECONCILE **只作用于 unknown 桶** | 新 CONSUME 不能动用 unknown 覆盖的量 |

**三条硬规则**：

1. `unknown` 不自动变 `available`（只由 RECONCILE 或显式 RELEASE 处理）；
2. `unknown` 不得重复计入 `consumed`（对账只认一次）；
3. 对账前，同一份资源**不得被再次分配**（因为 unknown 仍占 capacity）。

---

## 7. 幂等协议（裁决 D30 / D31）

### 7.1 D30：谁维护序号

| 结论 | 内容 |
|---|---|
| 调用方 | 生成稳定的 `operation_id`，**包括 `<n>` 序号** |
| 账本 | **只校验唯一性**，不替调用方生成业务意图 |
| 重试 | 复用原 `operation_id` |
| 新意图 | 必须新 `operation_id` |

**命名规范（只是约定，不是唯一性保证）**：

```
lease:<request_id>:reserve
lease:<request_id>:consume:<n>
lease:<request_id>:release:<from_bucket>:<n>
transfer:<txid>
unknown:<aid>:<resource>:<n>
reconcile:<aid>:<resource>:<n>
```

**唯一性的真正保证是账本侧的 `operation_id + fingerprint` 校验**，不是字符串格式。

### 7.2 D31：同 ID 不同参数 → `ID_CONFLICT`

```
CONSUME(op-001, qty=2)   → 生效
CONSUME(op-001, qty=3)   → **ID_CONFLICT**（拒绝）
```

必须：不覆盖、不改首次事件、不产生第二次业务效果、不当成普通重复。

### 7.3 请求指纹

```
fingerprint = SHA256( canonical(
    event_type, resource, reservation_id, target,
    qty, from_bucket
) )
```

**不含** `gen`、`at_us`、`event_id`——它们属于上下文，不属于业务意图（否则重启换代后重试会误判冲突）。

**规范化规则**：

1. 字段顺序固定（如上）；
2. 字段间分隔 `\x1f`，末尾追加 `\x1f`；
3. 缺省字段写空串（不是 `None` 字面量）；
4. 整数十进制、无前导零、无正号；
5. 禁止浮点；字符串 UTF-8、原样不转义；
6. 哈希 SHA-256，小写十六进制。

**判定**：

| 情形 | 结果 |
|---|---|
| 同 op + 同指纹 | 返回首次结果（幂等） |
| 同 op + 异指纹 | **`ID_CONFLICT`** |
| 新 op | 正常执行 |

### 7.4 六组幂等测试（设计级）

| # | 操作序列 | 期望 |
|---|---|---|
| I1 | `RESERVE(op=O1,5)`；再 `RESERVE(op=O1,5)` | 第二次返回首次 `reservation_id`；`reserved=5`（非 10） |
| I2 | `CONSUME(op=O2,2)`；再 `CONSUME(op=O2,2)` | `consumed=2`（非 4） |
| I3 | `CONSUME(op=O2,2)`；再 `CONSUME(op=O2,3)` | 第二次 `ID_CONFLICT`；`consumed` 仍 2 |
| I4 | `CONSUME(op=O2,2)`；`CONSUME(op=O3,1)` | 两次都生效；`consumed=3` |
| I5 | `TRANSFER(op=T1,3)`；再 `TRANSFER(op=T1,3)` | 目标不翻倍；`held` 总量不变 |
| I6 | `RECONCILE(op=R1,3,2)`；再同参数 | 第二次幂等；`consumed` 只加一次 |
| I7 | 一条 `REJECTED` 重试 | 返回首次拒绝结果；不产生第二次效果 |

---

## 8. 守恒检查器 C1–C13（重新推导）

### 8.1 新旧映射

| 旧（014） | 新（015） | 变化 |
|---|---|---|
| C1 池级守恒 | **C1a（消耗型）/ C1b（占用型）** | 按类拆公式 |
| C2 不超卖 | C2 | 不变 |
| C3 总量恒等 | **C3a / C3b** | 公式含 consumed / occupied |
| C4 持有可溯源 | C4 | 不变 |
| C5 代际不倒退 | C5 | 不变 |
| C6 按操作去重 | **C6'** | 加入指纹一致判定 |
| C7 event_id 唯一 | C7 | 不变 |
| C8 生命周期可追溯 | C8 | 增加 `from_bucket` 链 |
| C9 TRANSFER 守恒 | C9 | 不变 |
| C10 RECONCILE 不重复 | C10 | 不变 |
| — | **C11 指纹一致** | 新增 |
| — | **C12 RELEASE 来源合法** | 新增 |
| — | **C13 UNKNOWN 不自动回流** | 新增 |

### 8.2 公式与数值案例

| 编号 | 公式 | 数值案例（P_n=80） |
|---|---|---|
| **C1a** 消耗型守恒 | `reserved + consumed + unknown ≤ capacity` | 0+3+0=3 ≤ 80 ✓（示例 A 末态） |
| **C1b** 占用型守恒 | `reserved + occupied + unknown ≤ capacity` | 2+1+0=3 ≤ 80 ✓（示例 B 末态） |
| **C2** 不超卖 | `available ≥ 0` | 77 ≥ 0 ✓ |
| **C3a** | `available + reserved + consumed + unknown == capacity` | 77+0+3+0=80 ✓ |
| **C3b** | `available + reserved + occupied + unknown == capacity` | 77+2+1+0=80 ✓ |
| **C4** | 每份 held 可追到未终结 RESERVE | 构造无 RESERVE 的 CONSUME → 红 |
| **C5** | `CONSUME.gen ≥ RESERVE.gen` | 用 gen=3 消费 gen=5 的预留 → 红 |
| **C6'** | 同 op 不得两条生效事件，且不得跨 kind | I3 场景若生效 → 红 |
| **C7** | `event_id` 全局唯一 | 复制事件 → 红 |
| **C8** | RESERVE → (CONSUME\|TRANSFER\|MARK_UNKNOWN)* → (RELEASE\|EXHAUSTED\|RELEASED) | 孤儿 CONSUME → 红 |
| **C9** | 转移前后 `Σheld` 不变；源减 == 目标增 | 只加不减（历史 bug）→ 红 |
| **C10** | `unknown` 不被重复抵扣；`confirmed ≤ unknown` | 同 unknown 对账两次 → 红 |
| **C11** | 同 op 的指纹必须一致；不一致必须返回 ID_CONFLICT | I3 若被当成幂等返回首次 → 红 |
| **C12** | `RELEASE.from_bucket` 必须合法且不超该桶量；消耗型不得从 occupied 释放 | 从 consumed 释放 → 红 |
| **C13** | `unknown` 只能经 RECONCILE 或显式 RELEASE 减少；不得自动转 available | 时间推进后 unknown 自减 → 红 |

**没有弱化任何旧条件**：C1/C3 只是按类拆成两条，判定更严（各自等式必须成立）。

---

## 9. 启动分配与运行期统一核算

| 来源 | 记账 | operation_id | gen |
|---|---|---|---|
| 启动分配 | `RESERVE`（pool 按 `Budget.critical`） | `boot:<boot_id>:<aid>` | 0 |
| 运行期租约 | `RESERVE` + `CONSUME:n` + `RELEASE:from:n` | `lease:<request_id>:<action>[:<n>]` | ≥1 |

分母只有一个：`T / R`。

---

## 10. 重建与能力边界

```
rebuild(events): 跳过 REJECTED；按 (operation_id, fingerprint) 去重；
    指纹冲突 → replay_anomaly；前置不满足 → replay_anomaly；
    不删除、不修补，只记录。
```

| 层面 | 保证 |
|---|---|
| 进程内存异常安全 | 单条 append 失败即不入账 |
| **进程崩溃** | **不恢复**（内存对象） |
| **持久化** | **无** |

---

## 11. 未决

| # | 事项 | 说明 |
|---|---|---|
| D20 | `UNKNOWN_TTL` | 超期只告警 |
| D21 | `REJECTED` 是否计入 records/trace_hash | 影响基线 hash |
| D22 | C1–C13 编号是否并入 R2–R11 | 编号体系待定 |
| **D34** | 消耗型是否允许"未用预留直接过期回收"（不回 available 还是回） | 影响窗口结束语义 |
| **D35** | 占用型 `RELEASE(from=occupied)` 是否需要一个独立"终止占用"确认 | 与 Safety 的 HOLD 交互 |
