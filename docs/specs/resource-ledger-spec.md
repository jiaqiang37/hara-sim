# HARA Resource Ledger 详细设计（SPEC）

> 日期：2026-11-29（**016 修订**）
> 状态：**设计稿，未实施**。基线见 `HARA-BASELINE-FREEZE.md`。
> 定位：取代现有两个互不相通的计数器（`agents.ResourceRegistry` 与 `risk.LeaseManager.leases`）。

**016 修订摘要**：015 的 `reservation_remaining = qty − consumed_from_it − released_from_it` 对占用型算错（示例 B 得 0，实际剩 2）。根因是**用一个半成品公式代替分桶**。016 改为**五桶派生 + 逐预留守恒等式**，并闭合 RECONCILE、fingerprint、UNKNOWN 出口、TRANSFER 范围、REJECTED 重建。

---

## 1. 历史错误（保留，不删）

| 版本 | 错误 | 表现 |
|---|---|---|
| 014 | `held = 活跃预留 + 已消费未释放` | 消费不减 held，与案例 A"held 归零"矛盾 |
| 015 | `reservation_remaining = qty − consumed_from_it − released_from_it` | 示例 B（占用型）算得 0，实际 `reserved_remaining = 2` |

**015 错的机理**：占用型的 `CONSUME` 转成的是 `occupied`（不是 `consumed`），而 `RELEASE(from=occupied)` 减的是 `occupied`。把这两笔都当成"从 qty 里扣掉"，就把**仍在占用的 3**和**从未属于 reserved 的释放 2**混进同一个减法，结果必然对不上。

**修法不是改数字**，是让**每个桶各自记账**，并用一条恒等式把它们锁在一起（§3.3）。

---

## 2. 资源类型（015 定，016 不改）

| | 消耗型 Consumable | 占用型 Occupancy |
|---|---|---|
| 第一阶段实现 | **cpu、bus** | **不实现**（仅定义：ram、slot） |
| CONSUME 效果 | `reserved → consumed`（永久离开） | `reserved → occupied`（仍占用，可归还） |
| RELEASE 合法来源 | 仅 `reserved` | `reserved` 或 `occupied` |
| 守恒式 | `available + reserved + consumed + unknown = capacity` | `available + reserved + occupied + unknown = capacity` |

---

## 3. 数量模型（016 核心）

### 3.1 全局池级量（每 `(resource, pool)`）

| 量 | 性质 | 定义 |
|---|---|---|
| `capacity` | 配置 | 池容量 |
| `available` | 派生 | 见 §3.4 |
| `reserved` | 派生 | Σ 各预留的 `reserved_remaining` |
| `consumed` | 派生 | Σ 各预留的 `consumed_total`（仅消耗型） |
| `occupied` | 派生 | Σ 各预留的 `occupied_remaining`（仅占用型） |
| `unknown` | 派生 | Σ 各预留的 `unknown_remaining` |
| `held` | 派生 | 消耗型 `= reserved`；占用型 `= reserved + occupied`。**不是守恒项** |

### 3.2 逐预留五桶（016 新增）

每条 reservation 维护五个派生量：

| 桶 | 含义 | 谁增加 | 谁减少 |
|---|---|---|---|
| `reserved_remaining` | 已批、未用/未激活 | RESERVE | CONSUME、RELEASE(from=reserved)、MARK_UNKNOWN |
| `occupied_remaining` | 已激活、仍在占用（仅占用型） | CONSUME(占用型)、RECONCILE 确认 | RELEASE(from=occupied)、MARK_UNKNOWN |
| `consumed_total` | 已永久消耗（仅消耗型） | CONSUME(消耗型)、RECONCILE 确认 | **永不减少** |
| `unknown_remaining` | 不确定 | MARK_UNKNOWN | RECONCILE |
| `released_total` | 已归还池的累计（审计统计） | RELEASE、RECONCILE 退回部分 | **永不减少**；**不计入容量** |

### 3.3 逐预留恒等式（替代 015 的错公式）

```
qty == reserved_remaining + occupied_remaining + consumed_total
       + unknown_remaining + released_total
```

**这条是 016 的地基**：五桶之和恒等于 `qty`，任何事件都只是在桶之间搬运（或搬到 `released_total`），**没有桶可以凭空增减**。

### 3.4 全局守恒（由逐预留恒等式推导）

```
available = capacity − reserved − consumed − occupied − unknown
```

分类型等式：

```
消耗型：available + reserved + consumed + unknown == capacity
占用型：available + reserved + occupied + unknown == capacity
```

**`released_total` 不出现在任何守恒式里**——它是审计量，已经回到 `available` 了，再算一次就是重复计入。

### 3.5 reservation 状态：由桶派生，不另存字段

**关键决定**：`reservation_status` **不是独立字段**，而是桶的函数。这样"状态与数量矛盾"在结构上不可能出现。

派生优先级（自上而下，先命中先返回）：

| 序 | 状态 | 条件 |
|---|---|---|
| 1 | `UNKNOWN` | `unknown_remaining > 0` |
| 2 | `IN_USE` | `occupied_remaining > 0` |
| 3 | `PARTIALLY_USED` | `reserved_remaining > 0 ∧ (consumed_total > 0 ∨ occupied_remaining > 0 ∨ released_total > 0)` |
| 4 | `ACTIVE` | `reserved_remaining == qty`（未动过） |
| 5 | `EXHAUSTED` | `reserved_remaining == 0 ∧ occupied_remaining == 0 ∧ unknown_remaining == 0 ∧ consumed_total > 0` |
| 6 | `RELEASED` | `reserved_remaining == 0 ∧ occupied_remaining == 0 ∧ unknown_remaining == 0 ∧ consumed_total == 0 ∧ released_total > 0` |

**三条约束**：

1. 占用型 `occupied_remaining > 0` 时**不可能**是 `RELEASED`（优先级 2 先命中）；
2. 有 `unknown_remaining` 时**不可能**是终态（优先级 1 先命中）；
3. 五桶全 0 是不可能的（§3.3 恒等式保证至少一个桶 > 0，除非 `qty=0`，而 `qty>0` 是硬前置）。

---

## 4. 事件与转换（016 定稿）

### 4.1 事件字段

```python
@dataclass(frozen=True)
class Event:
    event_id: str
    operation_id: str
    fingerprint: str
    kind: str            # RESERVE|CONSUME|RELEASE|TRANSFER|MARK_UNKNOWN|RECONCILE|REJECTED
    gen: int
    aid: str
    resource: str
    pool: str
    qty: int | None            # RESERVE/CONSUME/RELEASE/TRANSFER 用
    reservation_id: str | None
    from_bucket: str | None    # RELEASE: "reserved" | "occupied"
    source_bucket: str | None  # MARK_UNKNOWN: 从哪个桶移出
    target: str | None
    target_reservation_id: str | None
    unknown_batch_id: str | None    # MARK_UNKNOWN 生成；RECONCILE 引用
    unknown_qty: int | None         # RECONCILE
    confirmed_qty: int | None       # RECONCILE
    reason: str
    at_us: int
```

### 4.2 RESERVE

| 项 | 内容 |
|---|---|
| 前置 | 已注册、`qty>0`、`available_pool ≥ qty`、池资格、`gen` 有效 |
| 变化 | `available −= qty`；`reserved += qty`；新预留 `reserved_remaining = qty` |
| 幂等 | 同 op + 同指纹 → 返回首次 `reservation_id` |
| 拒绝 | 超额/负数/池不符/gen 过期/指纹冲突 |
| 失败 | 只追加 `REJECTED`；无业务效果 |

### 4.3 CONSUME（只能用 `reserved_remaining`）

| 项 | 消耗型 | 占用型 |
|---|---|---|
| 前置 | `reserved_remaining ≥ qty`、gen 有效 | 同左 |
| 变化 | `reserved_remaining −= q`；`consumed_total += q`；池 `reserved −= q, consumed += q` | `reserved_remaining −= q`；`occupied_remaining += q`；池 `reserved −= q, occupied += q` |
| **禁止** | 从 `consumed/occupied/unknown/released_total` 扣减 | 同左 |

### 4.4 RELEASE（来源必须显式且合法）

| 项 | 消耗型 | 占用型 |
|---|---|---|
| 合法 `from_bucket` | **仅 `reserved`** | `reserved` 或 `occupied` |
| 变化 | 对应桶 `−= q`；`released_total += q`；池 `available += q`、源桶 `−= q` | 同左 |
| 非法 | `from=consumed` / `from=unknown` / 缺 `from_bucket` / 超量 | 同左 |

**`from=unknown` 在第一阶段一律拒绝**（§7）。

### 4.5 TRANSFER（第一阶段仅一种形态）

| 项 | 第一阶段 |
|---|---|
| 允许 | **消耗型**：`source.reserved → target.reserved` |
| 禁止 | 占用型任何转移：`NOT_IMPLEMENTED_PHASE1`；消耗型从 `consumed` 转移：非法 |
| 前置 | 源 `reserved_remaining ≥ qty`；目标有 maximum 余量；同 domain；同 class；gen 有效 |
| 变化 | 一条事件双效应：源 `reserved_remaining −= q`、`released_total` 不变；目标新建预留 `reserved_remaining = q`；池级 `reserved` 不变、`available` 不变 |
| 幂等 | 同 op + 同指纹 → 返回首次 `target_reservation_id` |
| 失败 | 只追加 `REJECTED`，两侧不变 |
| 不支持部分转移 | 一次事件只有一个 `qty`，不存在"转了一半" |

### 4.6 MARK_UNKNOWN

| 项 | 内容 |
|---|---|
| 前置 | 有依据；`source_bucket` ∈ {`reserved`,`occupied`} 且该桶量 ≥ `qty`；生成唯一 `unknown_batch_id` |
| 变化 | 源桶 `−= q`；`unknown_remaining += q`；池级对应桶 `−= q`、`unknown += q` |
| 幂等 | 同 op + 同指纹 → 不重复标记（返回原 `unknown_batch_id`） |
| 拒绝 | 无依据/超量/来源桶非法 |

### 4.7 RECONCILE（按类别，且必须引用批次）

参数统一命名为 `unknown_qty` / `confirmed_qty` / `returned_qty`：

```
returned_qty = unknown_qty − confirmed_qty
前置：0 ≤ confirmed_qty ≤ unknown_qty；且必须指定 unknown_batch_id
```

| 项 | 消耗型 | 占用型 |
|---|---|---|
| 变化 | `unknown_remaining −= unknown_qty`；`consumed_total += confirmed_qty`；`released_total += returned_qty`；池：`unknown −= uq`、`consumed += cq`、`available += rq` | `unknown_remaining −= uq`；`occupied_remaining += cq`；`released_total += rq`；池：`unknown −= uq`、`occupied += cq`、`available += rq` |
| 状态 | 派生（§3.5）：`r=0∧o=0∧u=0∧c>0` → `EXHAUSTED` | 派生：`o>0` → `IN_USE`；`r=0∧o=0∧u=0∧c=0∧rel>0` → `RELEASED` |
| **禁止** | "confirmed>0 → ACTIVE"（015 的错） | 同左 |
| 幂等 | 同 op + 同指纹 → 不重复；**同一 `unknown_batch_id` 只能被成功对账一次** | 同左 |
| 拒绝 | `c>u`；无该批次；批次已对账；`u` 与批次不匹配 |

---

## 5. 五套数值推演（全部可手算）

`P_n = 80`。

### 5.1 示例 A：消耗型

| 步 | 事件 | available | reserved | consumed | unknown | held | 逐预留桶 (r/o/c/u/rel) | 状态 |
|---|---|---|---|---|---|---|---|---|
| 0 | — | 80 | 0 | 0 | 0 | 0 | — | — |
| 1 | RESERVE 5 | 75 | 5 | 0 | 0 | 5 | 5/0/0/0/0 | ACTIVE |
| 2 | CONSUME 2 | 75 | 3 | 2 | 0 | 3 | 3/0/2/0/0 | PARTIALLY_USED |
| 3 | CONSUME 1 | 75 | 2 | 3 | 0 | 2 | 2/0/3/0/0 | PARTIALLY_USED |
| 4 | RELEASE(2, from=reserved) | 77 | 0 | 3 | 0 | **0** | 0/0/3/0/**2** | EXHAUSTED |

终态：`consumed=3`（永不回流）、`reserved=0`、`available=77`、`held=0`。
逐预留恒等：`5 = 0+0+3+0+2` ✓；池级：`77+0+3+0=80` ✓

### 5.2 示例 B：占用型（015 算错的那个）

| 步 | 事件 | available | reserved | occupied | unknown | held | 逐预留 (r/o/c/u/rel) | 状态 |
|---|---|---|---|---|---|---|---|---|
| 0 | — | 80 | 0 | 0 | 0 | 0 | — | — |
| 1 | RESERVE 5 | 75 | 5 | 0 | 0 | 5 | 5/0/0/0/0 | ACTIVE |
| 2 | CONSUME(激活) 3 | 75 | 2 | 3 | 0 | 5 | **2/3**/0/0/0 | IN_USE |
| 3 | RELEASE(2, from=occupied) | 77 | 2 | 1 | 0 | 3 | 2/**1**/0/0/**2** | IN_USE |

终态：`reserved=2`、`occupied=1`、`released_total=2`、`available=77`、`held=3`。
逐预留恒等：`5 = 2+1+0+0+2` ✓；池级：`77+2+0+1+0=80` ✓

**与 015 的差别**：015 用 `5−3−2=0` 得 `reserved_remaining=0`，与实际 2 矛盾；016 的分桶直接得 `reserved_remaining=2`。

### 5.3 示例 C：消耗型 RECONCILE 全确认

| 步 | 事件 | available | reserved | consumed | unknown | 状态 |
|---|---|---|---|---|---|---|
| 0 | RESERVE 5 | 75 | 5 | 0 | 0 | ACTIVE |
| 1 | CONSUME 2 | 75 | 3 | 2 | 0 | PARTIALLY_USED |
| 2 | MARK_UNKNOWN(3, from=reserved, ubid=U1) | 75 | 0 | 2 | 3 | UNKNOWN |
| 3 | RECONCILE(U1, uq=3, cq=3) | 75 | 0 | **5** | 0 | **EXHAUSTED** |

`returned_qty = 0`；池级 `75+0+5+0=80` ✓；逐预留 `5=0+0+5+0+0` ✓

### 5.4 示例 D：消耗型 RECONCILE 部分确认

| 步 | 事件 | available | reserved | consumed | unknown | 状态 |
|---|---|---|---|---|---|---|
| 2' | （同 C 的第 2 步） | 75 | 0 | 2 | 3 | UNKNOWN |
| 3 | RECONCILE(U1, uq=3, cq=2) | **76** | 0 | **4** | 0 | EXHAUSTED |

`returned_qty=1` 回 available；池级 `76+0+4+0=80` ✓

### 5.5 示例 E：占用型 RECONCILE（部分仍在占用）

| 步 | 事件 | available | reserved | occupied | unknown | 状态 |
|---|---|---|---|---|---|---|
| 0 | RESERVE 5 | 75 | 5 | 0 | 0 | ACTIVE |
| 1 | CONSUME(激活) 3 | 75 | 2 | 3 | 0 | IN_USE |
| 2 | MARK_UNKNOWN(3, from=occupied, U2) | 75 | 2 | 0 | 3 | UNKNOWN |
| 3 | RECONCILE(U2, uq=3, cq=2) | 76 | 2 | **2** | 0 | **IN_USE** |

池级 `76+2+0+2+0=80` ✓；`occupied>0` ⇒ 状态必须是 IN_USE，**不是** RELEASED。

### 5.6 示例 F：占用型 RECONCILE 全部结束

| 步 | 事件 | available | reserved | occupied | unknown | 状态 |
|---|---|---|---|---|---|---|
| 2 | MARK_UNKNOWN(3, from=occupied, U2) | 75 | 2 | 0 | 3 | UNKNOWN |
| 3 | RECONCILE(U2, uq=3, cq=0) | **78** | 2 | 0 | 0 | PARTIALLY_USED（`reserved=2>0`） |
| 4 | RELEASE(2, from=reserved) | **80** | 0 | 0 | 0 | **RELEASED** |

池级 `80+0+0+0+0=80` ✓

### 5.7 示例 G：TRANSFER（第一阶段唯一形态）

```
source reserved_remaining = 5；TRANSFER 3 → target
```

| 侧 | 转移前 | 转移后 |
|---|---|---|
| 源 `reserved_remaining` | 5 | 2 |
| 目标 `reserved_remaining` | 0 | 3 |
| 池 `available` | 75 | **75（不变）** |
| 池 `reserved` | 5 | **5（不变）** |
| Σheld | 5 | **5（不变）** |

守恒：`75+5+0+0=80` 前后一致 ✓

---

## 6. 请求指纹（016 完整定义）

### 6.1 按事件类型的规范化字段集（有序）

| 事件 | 字段（顺序固定） |
|---|---|
| RESERVE | `aid, resource, pool, qty` |
| CONSUME | `aid, resource, pool, reservation_id, qty` |
| RELEASE | `aid, resource, pool, reservation_id, from_bucket, qty` |
| TRANSFER | `aid(source), target, resource, reservation_id(source), target_reservation_id, qty` |
| MARK_UNKNOWN | `aid, resource, reservation_id, source_bucket, qty, unknown_batch_id` |
| RECONCILE | `aid, resource, reservation_id, unknown_batch_id, unknown_qty, confirmed_qty` |

**不进入指纹的字段**（账本或上下文生成，不属于调用方意图）：`event_id`、`gen`、`at_us`、`reason`、`fingerprint` 本身。

**必须进入的字段**：任何会改变"授权对象、资源池、来源桶、数量、状态转换结果"的参数——上表已逐项覆盖 `aid`/`pool`/`from_bucket`/`source_bucket`/`target`/`target_reservation_id`/`unknown_batch_id`/`unknown_qty`/`confirmed_qty`。

### 6.2 规范化编码（长度前缀，杜绝拼接歧义）

```
fp_input = "v1"
for (name, value) in ordered_fields:
    v = encode(value)
    fp_input += f"|{name}={len(v.encode('utf-8'))}:{v}"
fingerprint = sha256(fp_input.encode("utf-8")).hexdigest()
```

规则：

| 项 | 规则 |
|---|---|
| 字段顺序 | 按 §6.1 表，**固定**，不排序 |
| 空值 | `None` → 长度 0 的空串（`|name=0:`），与"字段缺失"在编码上**可区分**（缺失则整段不出现） |
| 字符串 | UTF-8 原样，不转义；含 `\|` 也不影响（因为长度前缀） |
| 整数 | 十进制、无前导零、无正号、无千分位 |
| 枚举 | **小写**（`reserved`/`occupied`/`consumable`/`occupancy`） |
| 布尔 | `0`/`1` |
| 未知字段 | **拒绝**（严格模式），不允许静默忽略 |
| 版本变化 | `v1` 前缀；不兼容变更 → `v2`，且 v1 的 op 不得与 v2 比较（视为不同域） |

**为什么用长度前缀**：`"a=1|b=23"` 与 `"a=12|b=3"` 用纯拼接会撞；长度前缀让每个值边界可判定，编码到字段的唯一解析。

### 6.3 判定

| 情形 | 结果 |
|---|---|
| 同 op + 同 fp | 返回首次结果（幂等，含 `REJECTED` 首次结果） |
| 同 op + 异 fp | **`ID_CONFLICT`**：不改原结果、不产生第二次效果、额外写一条 `REJECTED(reason=id_conflict, of_op=原 op)` |
| 新 op | 正常处理 |

### 6.4 八组幂等测试（设计级）

| # | 序列 | 期望 | 验证点 |
|---|---|---|---|
| I1 | `RESERVE(O1,5)` ×2 | 一次生效，返回同 `reservation_id` | RESERVE 重试 |
| I2 | `CONSUME(O2,2)` ×2 | `consumed=2` | CONSUME 重试 |
| I3 | `CONSUME(O2,2)` → `CONSUME(O2,3)` | 第二次 `ID_CONFLICT` | 数量冲突 |
| I4 | `CONSUME(O2,aid=motion,2)` → `CONSUME(O2,aid=task,2)` | 第二次 `ID_CONFLICT` | aid 冲突 |
| I5 | `RESERVE(O3,pool=normal,5)` → `RESERVE(O3,pool=safety,5)` | 第二次 `ID_CONFLICT` | pool 冲突 |
| I6 | `TRANSFER(T1,target=perception,3)` → `TRANSFER(T1,target=task,3)` | 第二次 `ID_CONFLICT` | 目标冲突 |
| I7 | `RECONCILE(R1,uq=3,cq=2)` → `RECONCILE(R1,uq=3,cq=1)` | 第二次 `ID_CONFLICT` | confirmed 冲突 |
| I8 | `RECONCILE(R1,U1,...)` → `RECONCILE(R2,U1,...)`（不同 op，同一批次） | 第二次拒绝（批次已对账） | 批次不可复用 |

---

## 7. UNKNOWN 的唯一出口（016 收紧）

**第一阶段规则**：`UNKNOWN` **只能**由 `RECONCILE` 离开。

| 尝试 | 结果 | 理由 |
|---|---|---|
| `RELEASE(from=unknown)` | **拒绝**（`illegal_source`） | 未知 = 可能仍被占用；直接释放 = 可能超卖 |
| 时间推进自动回流 | **禁止** | 时间不是证据 |
| `RECONCILE` 且 `confirmed=0` | 允许 → 全部退回 available | 有证据表明未发生 |
| `RECONCILE` 失败/证据不足 | 保持 `UNKNOWN` | 保守 |

**若未来要允许人工释放 UNKNOWN**，必须先定义：授权主体、所需证据（执行停止证明）、如何排除"仍在执行"、是否新增独立事件、如何防误释放导致超卖。**在定义齐之前不开放。**

---

## 8. REJECTED 与重建（016 修复）

### 8.1 问题

015 §10 说"rebuild 跳过 REJECTED"，但 §7.4 又要求"被拒操作重试返回首次拒绝结果"。若重建完全跳过，幂等索引里就没有这条记录，重试会在条件变化后**被重新执行**——同一业务意图产生两种结果。

### 8.2 修法：数量派生跳过，幂等索引保留

```
rebuild(events):
    for e in events (按 at_us, event_id):
        if e.kind == REJECTED:
            幂等索引[e.operation_id] = (e.fingerprint, "REJECTED:" + e.reason)   # ← 保留
            continue                                                             # ← 不影响数量
        if e.operation_id in 幂等索引:
            if 指纹相同: 记 replay_duplicate，跳过
            else:        记 replay_conflict，跳过
        else:
            应用(e)；幂等索引[e.operation_id] = (e.fingerprint, "APPLIED")
```

| 项 | 结论 |
|---|---|
| REJECTED 是否影响资源数量 | **否** |
| REJECTED 是否属于不可变记录 | **是**（仍追加、仍审计） |
| REJECTED 是否进入幂等索引 | **是**（否则重试会重放） |
| 如何区分 | `kind == REJECTED` 且索引值以 `REJECTED:` 开头 |
| `ID_CONFLICT` 是否独立记录 | **是**：额外一条 `REJECTED(reason=id_conflict, of_op=原 op)`，**不改原操作结果** |

### 8.3 操作序列示例

```
t1 CONSUME(O9, qty=2) → 生效（consumed=2）
t2 同 O9 qty=2 重试    → 幂等，返回首次
t3 CONSUME(O9, qty=3)  → ID_CONFLICT，写 REJECTED(id_conflict, of_op=O9)
t4 重建                → 索引里 O9 = (fp(qty=2), APPLIED)；数量只算 t1
t5 条件变化后重试 O9 qty=2 → 仍返回首次结果（不因条件变化而重放）
```

---

## 9. 守恒检查器 C1–C13（016 定稿）

| 编号 | 条件 | 正常案例（PASS） | 负控制（FAIL） | 需要字段 |
|---|---|---|---|---|
| **C1a** | 消耗型：`reserved+consumed+unknown ≤ capacity` | 示例 A 末态 `0+3+0=3≤80` | 手工把 consumed 记 81 → FAIL | — |
| **C1b** | 占用型：`reserved+occupied+unknown ≤ capacity` | 示例 B 末态 `2+1+0=3≤80` | occupied 记 79 且 reserved 5 → FAIL | — |
| **C2** | `available ≥ 0` | 示例 A `77` | 超额 RESERVE 使 available=-1 → FAIL | — |
| **C3a** | 消耗型：`available+reserved+consumed+unknown == capacity` | `77+0+3+0=80` | 删一条 RELEASE → 等式破 → FAIL | — |
| **C3b** | 占用型：`available+reserved+occupied+unknown == capacity` | `77+2+0+1+0=80` | 只减 occupied 不加 available → FAIL | — |
| **C3c** | 逐预留：`qty == r+o+c+u+rel` | 示例 B `5=2+1+0+0+2` | 015 的错公式 → 算得 `5≠0+...` → FAIL | 五桶 |
| **C4** | 每份 held 可追到未终结 RESERVE | 正常链路 | 手工写无 RESERVE 的 CONSUME → FAIL | `origin_request_id` |
| **C5** | `CONSUME.gen ≥ RESERVE.gen` | 同代际 | 用旧 gen 消费 → FAIL | `gen` |
| **C6** | 同一 `operation_id` 不得两条生效事件；不得跨 `kind` | I1 幂等 | 同 op 先 RESERVE 再 CONSUME → FAIL | `operation_id`,`kind` |
| **C7** | `event_id` 全局唯一 | 正常 | 复制一条改内容不改 id → FAIL | `event_id` |
| **C8** | 状态由桶派生且转换合法（§3.5） | 示例 E 为 `IN_USE` | 把 `occupied>0` 的预留标 `RELEASED` → FAIL | 五桶 |
| **C9** | TRANSFER 前后 `Σheld` 不变；源减==目标增；同 class | 示例 G `5→5` | 只加不减 → FAIL | `target_reservation_id` |
| **C10** | 同一 `unknown_batch_id` 只成功对账一次；`confirmed ≤ unknown` | 示例 C | I8 同批次两次对账 → FAIL | `unknown_batch_id` |
| **C11** | 同 op 指纹一致；异指纹必须 `ID_CONFLICT` | I3 得 conflict | 异指纹被当幂等返回首次 → FAIL | `fingerprint` |
| **C12** | `RELEASE.from_bucket` 合法且不超该桶；不得从 consumed/unknown 释放 | 示例 A 从 reserved | `from=unknown` → FAIL | `from_bucket` |
| **C13** | UNKNOWN 只能经 RECONCILE 退出；不自动回流；不允许普通 RELEASE | 示例 C/D | 时间推进后 unknown 自减 → FAIL | `unknown_batch_id` |

**新增字段需求（C4 明确）**：为证明"每份 held 可溯源"，`Event` 需增加 `origin_request_id`（RESERVE 时写入，后续事件继承），否则 C4 只能靠外部推断。

**没有弱化任何旧条件**：C1/C3 分两类各自等式；C3c 是 016 新增的"逐预留恒等"，比池级更严。

---

## 10. 第一阶段范围声明（统一引用）

| 项 | 内容 |
|---|---|
| 实现的资源类型 | **仅消耗型：`cpu`、`bus`** |
| 占用型（`ram`、`slot`） | **仅设计定义**，`NOT_IMPLEMENTED_PHASE1` |
| TRANSFER | 仅 `consumable reserved → reserved`；占用型转移 `NOT_IMPLEMENTED_PHASE1` |
| UNKNOWN 出口 | 仅 `RECONCILE` |
| 持久化 | 无 |
| 崩溃恢复 | 无 |

---

## 11. 未决

| # | 事项 |
|---|---|
| D20 | `UNKNOWN_TTL`（仅告警） |
| D21 | `REJECTED` 是否计入 `records`/`trace_hash`（016 建议：计入，因其进入幂等索引） |
| D22 | C1–C13 是否并入 R2–R11 编号体系 |
| D34 | 消耗型"未用预留到期"：作废还是退回 available |
| D35 | 占用型"终止占用"是否需要独立确认（第一阶段不实现占用型，可延后） |
| **D36** | 指纹严格模式拒绝未知字段，未来加字段是否需要 `v2`（建议：是） |
