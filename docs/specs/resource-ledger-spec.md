# HARA Resource Ledger 详细设计（SPEC）

> 日期：2026-11-29（**026 修订**：归属校验前置于重建、新增 C2b；此前 021 修订：C14 原始顺序校验、seq 原子分配、D1/D2 状态同步）
> 状态：**设计稿，未实施**。基线见 `HARA-BASELINE-FREEZE.md`。
> 定位：取代现有两个互不相通的计数器（`agents.ResourceRegistry` 与 `risk.LeaseManager.leases`）。

**017–021 修订摘要**：016 的三处协议矛盾——
① TRANSFER 使源预留五桶之和 < `qty`（缺"转出"桶）；
② `ID_CONFLICT` 的 REJECTED 记录可能与原操作共享 `operation_id`，重建时覆盖首次结果；
③ 指纹里混进了 Ledger 自动生成的 ID（`unknown_batch_id`/`target_reservation_id`）。
本版新增第六桶 `transferred_out_total`、三索引重建模型、字段来源标注（CALLER_INPUT / LEDGER_GENERATED），并补齐 `origin_request_id`。

---

## 1. 历史错误（保留，不删）

| 版本 | 错误 | 表现 |
|---|---|---|
| 014 | `held = 活跃预留 + 已消费未释放` | 与"held 归零"矛盾 |
| 015 | `reservation_remaining = qty − consumed − released` | 占用型算错（示例 B 得 0，实际剩 2） |
| 016 | 五桶恒等 `qty = r+o+c+u+rel`；TRANSFER 只减 `reserved_remaining` | **转出 3 后源预留 `5 ≠ 2+0+0+0+0`**——恒等式自己破 |
| 016 | `rebuild` 把 REJECTED 写入同一 `operation_id` 索引 | `ID_CONFLICT` 会覆盖原 APPLIED 结果 |
| 016 | 指纹含 `unknown_batch_id`（Ledger 生成） | 调用方首次请求时拿不到，无法算指纹 |

**共性**：每次都是"用一个字段/公式表达两件不同的事"。017 的修法仍是拆——第六个桶、第三个索引、字段来源标注。

---

## 2. 资源类型（015 定，017 不改）

| | 消耗型 Consumable | 占用型 Occupancy |
|---|---|---|
| 第一阶段实现 | **cpu、bus** | **不实现**（仅定义：ram、slot） |
| CONSUME | `reserved → consumed`（永久离开） | `reserved → occupied`（仍占用） |
| RELEASE 合法来源 | 仅 `reserved` | `reserved` 或 `occupied` |
| 全局守恒 | `available + reserved + consumed + unknown = capacity` | `available + reserved + occupied + unknown = capacity` |

---

## 3. 数量模型（017：六桶）

### 3.1 全局池级量

| 量 | 性质 | 定义 |
|---|---|---|
| `capacity` | 配置 | 池容量 |
| `available` | 派生 | `capacity − reserved − consumed − occupied − unknown` |
| `reserved` | 派生 | Σ `reserved_remaining` |
| `consumed` | 派生 | Σ `consumed_total`（仅消耗型） |
| `occupied` | 派生 | Σ `occupied_remaining`（仅占用型） |
| `unknown` | 派生 | Σ `unknown_remaining` |
| `held` | 派生 | 消耗型 `= reserved`；占用型 `= reserved + occupied`。**非守恒项** |

### 3.2 逐预留六桶

| 桶 | 含义 | 谁增加 | 谁减少 | 进全局守恒？ |
|---|---|---|---|---|
| `reserved_remaining` | 已批未用 | RESERVE | CONSUME、RELEASE(reserved)、MARK_UNKNOWN | ✅ `reserved` |
| `occupied_remaining` | 已激活仍占用（占用型） | CONSUME(占用型)、RECONCILE | RELEASE(occupied)、MARK_UNKNOWN | ✅ `occupied` |
| `consumed_total` | 已永久消耗（消耗型） | CONSUME(消耗型)、RECONCILE | **永不减** | ✅ `consumed` |
| `unknown_remaining` | 不确定 | MARK_UNKNOWN | RECONCILE | ✅ `unknown` |
| `released_total` | 已归还池的累计 | RELEASE、RECONCILE 退回 | **永不减** | ❌ 审计桶 |
| **`transferred_out_total`** | **已转出的累计（017 新增）** | **TRANSFER（源侧）** | **永不减** | ❌ 审计桶 |

**为什么必须新增 `transferred_out_total`**：转出既不是"归还池"（资源仍在池内，只是换了 owner），也不是"消耗"（还能被目标用）。塞进 `released_total` 会让"归还池"的语义失真；不计入任何桶则恒等式破。**唯一严谨做法是给它一个自己的桶。**

### 3.3 逐预留恒等式（017 定稿）

```
qty == reserved_remaining + occupied_remaining + consumed_total
       + unknown_remaining + released_total + transferred_out_total
```

任何事件只在桶间搬运，或把量搬到 `released_total` / `transferred_out_total` 这两个**终态审计桶**。

### 3.4 为什么两个审计桶不进全局守恒

| 桶 | 资源实际去了哪 | 全局是否仍在账上 |
|---|---|---|
| `released_total` | 回到 `available` | ✅ 已在 `available` 里计过一次 |
| `transferred_out_total` | 变成**目标预留**的 `reserved_remaining` | ✅ 已在目标预留里计过一次 |

**若把它们也算进池级等式，就是重复计入**——这正是 §3.4 必须写清的原因。

### 3.5 reservation 状态：由桶派生，不存字段

优先级自上而下，先命中先返回：

| 序 | 状态 | 条件 |
|---|---|---|
| 1 | `UNKNOWN` | `u > 0` |
| 2 | `IN_USE` | `o > 0` |
| 3 | `PARTIALLY_USED` | `r > 0 ∧ (c>0 ∨ o>0 ∨ rel>0 ∨ tout>0)` |
| 4 | `ACTIVE` | `r == qty` |
| 5 | `EXHAUSTED` | `r=0 ∧ o=0 ∧ u=0 ∧ c>0` |
| 6 | `TRANSFERRED` | `r=0 ∧ o=0 ∧ u=0 ∧ c=0 ∧ tout>0 ∧ rel==0` |
| 7 | `RELEASED` | `r=0 ∧ o=0 ∧ u=0 ∧ c=0 ∧ tout=0 ∧ rel>0` |
| 8 | `CLOSED_MIXED` | `r=0 ∧ o=0 ∧ u=0 ∧ c=0 ∧ tout>0 ∧ rel>0` |

**为什么加 `CLOSED_MIXED`**：既转出又归还的预留，若强行归到 `TRANSFERRED` 或 `RELEASED` 都是隐瞒事实。宁可多一个状态，也不让审计失真。

---

## 4. 事件结构（017：补 `origin_request_id`）

```python
@dataclass(frozen=True)
class Event:
    event_id: str                 # LEDGER_GENERATED，全局唯一标识；**不承担排序语义**
    ledger_seq: int               # 020 新增：LEDGER_GENERATED，严格单调递增，**重建的唯一权威顺序**
    operation_id: str             # CALLER_INPUT
    fingerprint: str              # LEDGER_COMPUTED（由 CALLER_INPUT 字段算出）
    kind: str
    gen: int
    aid: str
    resource: str
    pool: str
    qty: int | None
    reservation_id: str | None
    from_bucket: str | None
    source_bucket: str | None
    target: str | None
    target_reservation_id: str | None      # LEDGER_GENERATED（TRANSFER）
    unknown_batch_id: str | None           # LEDGER_GENERATED（MARK_UNKNOWN）/ CALLER_INPUT（RECONCILE）
    unknown_qty: int | None
    confirmed_qty: int | None
    origin_request_id: str | None          # 017 新增：**本事件所属预留（源侧）**的溯源根
    target_origin_request_id: str | None   # 019 新增：TRANSFER 目标预留的溯源根（= 本 TRANSFER 的 op）
    parent_reservation_id: str | None      # 019 明确作用域：**仅 TRANSFER**，值 = 源 reservation_id
    rejection_class: str | None            # 019 新增：BUSINESS | CONTEXT | ID_CONFLICT（仅 kind=REJECTED）
    reason: str
    at_us: int
```

### 4.1 `origin_request_id` 的生成与继承（P0-4）

| 事件 | `origin_request_id` | `parent_reservation_id` |
|---|---|---|
| RESERVE | = 本事件的 `operation_id`（**自生根**） | `None` |
| CONSUME / RELEASE / MARK_UNKNOWN / RECONCILE | 继承其 `reservation_id` 的 `origin_request_id` | 继承 |
| TRANSFER（同一条事件，**双来源字段**） | `origin_request_id` = **源预留**的 origin（继承）<br>`target_origin_request_id` = **本 TRANSFER 的 `operation_id`**（目标的新根） | = 源 `reservation_id`（作用域仅目标侧） |

**018 关键补充：预留有两种合法创建来源**

| 创建来源 | 创建记录 | 识别字段 | `origin_request_id` |
|---|---|---|---|
| **普通 RESERVE** | `kind=RESERVE` 事件本身 | `reservation_id` | = 该 RESERVE 的 `operation_id` |
| **TRANSFER 目标侧** | `kind=TRANSFER` 事件本身（同一条事件承载四个效应） | `target_reservation_id` | = 该 TRANSFER 的 `operation_id` |

**不伪造 RESERVE**：TRANSFER 的目标预留**不得**再补一条 `RESERVE` 事件——那会二次改变 `available`/`reserved`，破坏守恒。一条 TRANSFER 事件同时记录：

```
① 源 reserved_remaining −= q
② 源 transferred_out_total += q
③ 目标预留创建（target_reservation_id）
④ 目标 origin_request_id = 本 TRANSFER 的 operation_id
⑤ 目标 parent_reservation_id = 源 reservation_id
```

**重建时如何唯一识别目标预留的创建来源**：

```
creation_record(res) :=
    RESERVE 事件 where reservation_id == res       若存在（且唯一）
  | TRANSFER 事件 where target_reservation_id == res 若存在（且唯一）
  | None                                             → C4 FAIL（无合法创建记录）
```

**禁止**：同一 `reservation_id` 同时被 RESERVE 与 TRANSFER 声明为创建（视为重复创建 → C4 FAIL）。

**为什么目标要开新根而不是继承**：目标预留在业务上是"另一份额度"，它的持有者、用途、到期都可能不同。用 `parent_reservation_id` 保留来源链，比强行继承更可审计。

### 4.2 C4 的检查规则（019 改：字段读取改用双来源字段）

**旧错误（017）**：C4 第一步要求"每个预留必须存在一条 RESERVE，且 `origin_request_id == 该 RESERVE 的 operation_id`"。这与 TRANSFER 直接创建目标预留冲突——目标预留根本没有 RESERVE 事件。

**018 定稿：C4 接受两种合法创建来源，但来源追踪要求不降低。**

```
C4(state) 对每个存在的预留 res：
  ① 创建记录唯一
     record = creation_record(res)            # 见 §4.1
     record 必须存在，且不得同时存在 RESERVE 与 TRANSFER 两条声明（重复创建 → FAIL）
  ② 创建类型与 origin 匹配
     if record.kind == RESERVE:
         res.origin_request_id == record.operation_id
     if record.kind == TRANSFER:
         record.target_reservation_id == res
         res.origin_request_id == record.target_origin_request_id   # ← 019：读目标侧字段
         res.parent_reservation_id == record.reservation_id
  ③ 后续事件继承 origin
     对该 res 的每条 CONSUME / RELEASE / MARK_UNKNOWN / RECONCILE：
         e.origin_request_id == res.origin_request_id
  ④ 转移链有效性
     if record.kind == TRANSFER:
         父预留 parent = record.reservation_id 必须存在于账本
         且 record.qty ≤ 父预留当时可转出量（由父的 tout 累计核对）
  ⑤ 父预留不需要仍活跃
     父已被 RELEASED / EXHAUSTED / CLOSED_MIXED 不影响 ④ 成立
     —— 来源链是历史事实，不随活跃性消失
```

**负控制**：手工删除一条 RESERVE 但保留其 CONSUME → ① FAIL；手工写 `CONSUME` 的 origin 指向别的预留 → ③ FAIL。

---

## 5. 事件与转换（017 定稿）

### 5.1 RESERVE

| 项 | 内容 |
|---|---|
| 前置 | 已注册、`qty>0`、`available_pool ≥ qty`、池资格、gen 有效 |
| 变化 | `available −= qty`；池 `reserved += qty`；新预留 `reserved_remaining = qty`、`origin_request_id = 本 op` |
| 幂等 | 同 op + 同指纹 → 返回首次 `reservation_id` |

### 5.2 CONSUME（只用 `reserved_remaining`）

| 项 | 消耗型 | 占用型 |
|---|---|---|
| 变化 | `reserved_remaining −= q`；`consumed_total += q`；池 `reserved −= q, consumed += q` | `reserved_remaining −= q`；`occupied_remaining += q`；池 `reserved −= q, occupied += q` |

### 5.3 RELEASE

| 项 | 消耗型 | 占用型 |
|---|---|---|
| 合法来源 | 仅 `reserved` | `reserved` 或 `occupied` |
| 变化 | 源桶 `−= q`；`released_total += q`；池 `available += q`、源桶 `−= q` | 同左 |
| 禁止 | `from=consumed` / `from=unknown` / 缺失 / 超量 | 同左 |

### 5.4 TRANSFER（017 修正：源侧必须有桶承接）

| 项 | 第一阶段 |
|---|---|
| 允许形态 | **消耗型**：`source.reserved → target.reserved` |
| 禁止 | 占用型任何转移（`NOT_IMPLEMENTED_PHASE1`）；从 `consumed`/`unknown` 转出 |
| 源侧变化 | `source.reserved_remaining −= q`；**`source.transferred_out_total += q`**；（池 `reserved` 不变） |
| 目标侧变化 | 新建预留，`reserved_remaining = q`、`origin_request_id = 本 op`、`parent_reservation_id = 源 id`；（池 `reserved` 不变） |
| 幂等 | 同 op + 同指纹 → 返回首次 `target_reservation_id`（**该 ID 由 Ledger 生成，不在指纹内**） |
| 失败 | 只追加 `REJECTED`，两侧不变 |

### 5.5 MARK_UNKNOWN

| 项 | 内容 |
|---|---|
| 前置 | 有依据；`source_bucket` ∈ {reserved, occupied} 且该桶 ≥ qty；**Ledger 生成 `unknown_batch_id`** |
| 变化 | 源桶 `−= q`；`unknown_remaining += q`；池同步 |
| 幂等 | 同 op + 同指纹 → 返回**首次**生成的 `unknown_batch_id`（ID 不参与指纹） |

### 5.6 RECONCILE

| 项 | 内容 |
|---|---|
| 参数 | `unknown_qty`、`confirmed_qty`、`returned_qty = unknown_qty − confirmed_qty`；`unknown_batch_id` 由**调用方传入**（来自首次响应） |
| 前置 | `0 ≤ confirmed ≤ unknown`；批次存在且未被对账 |
| 消耗型变化 | `unknown_remaining −= uq`；`consumed_total += cq`；`released_total += rq`；池：`unknown −= uq`、`consumed += cq`、`available += rq` |
| 占用型变化 | `unknown_remaining −= uq`；`occupied_remaining += cq`；`released_total += rq`；池：`unknown −= uq`、`occupied += cq`、`available += rq` |
| 状态 | 派生（§3.5）；**禁止"confirmed>0 → ACTIVE"** |
| 幂等 | 同 op + 同指纹 → 不重复；同一 `unknown_batch_id` 只能成功对账一次 |

---

## 6. 数值推演（017 补齐 TRANSFER 三层算例）

`P_n = 80`。

### 6.1 示例 A：消耗型全生命周期

| 步 | 事件 | avail | reserved | consumed | 桶 r/o/c/u/rel/tout | 状态 |
|---|---|---|---|---|---|---|
| 1 | RESERVE 5 | 75 | 5 | 0 | 5/0/0/0/0/0 | ACTIVE |
| 2 | CONSUME 2 | 75 | 3 | 2 | 3/0/2/0/0/0 | PARTIALLY_USED |
| 3 | CONSUME 1 | 75 | 2 | 3 | 2/0/3/0/0/0 | PARTIALLY_USED |
| 4 | RELEASE(2, reserved) | 77 | 0 | 3 | 0/0/3/0/2/0 | EXHAUSTED |

恒等：`5 = 0+0+3+0+2+0` ✓；池：`77+0+3+0 = 80` ✓

### 6.2 示例 B：占用型

| 步 | 事件 | avail | reserved | occupied | 桶 | 状态 |
|---|---|---|---|---|---|---|
| 1 | RESERVE 5 | 75 | 5 | 0 | 5/0/0/0/0/0 | ACTIVE |
| 2 | CONSUME(激活) 3 | 75 | 2 | 3 | 2/3/0/0/0/0 | IN_USE |
| 3 | RELEASE(2, occupied) | 77 | 2 | 1 | 2/1/0/0/2/0 | IN_USE |

恒等：`5 = 2+1+0+0+2+0` ✓；池：`77+2+0+1+0 = 80` ✓

### 6.3 示例 G：TRANSFER 三层算例（017 新增）

源预留 `qty=5`，当前 `reserved_remaining=5`；转出 3 给 perception。

**转移前**

| 层 | 值 |
|---|---|
| 源预留 | `qty=5`, r=5, o=0, c=0, u=0, rel=0, tout=0 → 恒等 `5=5+0+0+0+0+0` ✓ |
| 目标 | 不存在 |
| 池（normal） | `available=75`, `reserved=5`, `consumed=0`, `unknown=0` → `75+5=80` ✓ |

**转移后**

| 层 | 值 |
|---|---|
| 源预留 | `qty=5`, **r=2**, o=0, c=0, u=0, rel=0, **tout=3** → 恒等 `5=2+0+0+0+0+3` ✓ |
| 目标预留 | 新建 `qty=3`, r=3, tout=0；`origin_request_id=T-op`、`parent_reservation_id=源 id` → 恒等 `3=3+…` ✓ |
| 池（normal） | `available=75`（不变）, `reserved=5`（2+3，不变）, `consumed=0`, `unknown=0` → `75+5=80` ✓ |

**三层都守恒**：源 `5=5`、目标 `0→3`、池 `reserved 5→5`。

### 6.4 示例 H：转出后再释放（混合终态）

承接 6.3，源再 `RELEASE(2, from=reserved)`：

| 桶 | 值 |
|---|---|
| r / o / c / u / rel / tout | 0/0/0/0/**2**/**3** |

恒等 `5 = 0+0+0+0+2+3` ✓；状态 **`CLOSED_MIXED`**（既转出又归还）。
池：`available=77`, `reserved=3`（目标那 3）→ `77+3=80` ✓

### 6.5 示例 C/D：RECONCILE（消耗型）

| 步 | 事件 | avail | reserved | consumed | unknown | 状态 |
|---|---|---|---|---|---|---|
| 0 | RESERVE 5 | 75 | 5 | 0 | 0 | ACTIVE |
| 1 | CONSUME 2 | 75 | 3 | 2 | 0 | PARTIALLY_USED |
| 2 | MARK_UNKNOWN(3, reserved, U1) | 75 | 0 | 2 | 3 | UNKNOWN |
| 3a | RECONCILE(U1, uq=3, cq=3) | 75 | 0 | **5** | 0 | **EXHAUSTED** |
| 3b | RECONCILE(U1, uq=3, cq=2) | **76** | 0 | **4** | 0 | EXHAUSTED |

3a：恒等 `5=0+0+5+0+0+0` ✓；3b：`5=0+0+4+0+1+0` ✓（`released_total=1` 为退回部分）

### 6.6 示例 E/F：RECONCILE（占用型）

| 步 | 事件 | avail | reserved | occupied | unknown | 状态 |
|---|---|---|---|---|---|---|
| 2 | MARK_UNKNOWN(3, occupied, U2) | 75 | 2 | 0 | 3 | UNKNOWN |
| 3e | RECONCILE(U2, uq=3, cq=2) | 76 | 2 | **2** | 0 | **IN_USE** |
| 3f | RECONCILE(U2, uq=3, cq=0) | **78** | 2 | 0 | 0 | PARTIALLY_USED |

3e：`occupied>0` ⇒ 必须是 `IN_USE`，**不是** RELEASED。3f：`r=2>0` ⇒ 非终态。

---

## 7. 请求指纹（017：只含 CALLER_INPUT）

### 7.1 字段来源标注

| 事件 | 字段（顺序固定） | 来源 |
|---|---|---|
| RESERVE | `kind, aid, resource, pool, qty` | 全 CALLER_INPUT |
| CONSUME | `kind, aid, resource, pool, reservation_id, qty` | reservation_id 由调用方从首次响应获得 → CALLER_INPUT |
| RELEASE | `kind, aid, resource, pool, reservation_id, from_bucket, qty` | 全 CALLER_INPUT |
| TRANSFER | `kind, aid, target, resource, reservation_id, qty` | **不含 `target_reservation_id`（LEDGER_GENERATED）** |
| MARK_UNKNOWN | `kind, aid, resource, reservation_id, source_bucket, qty` | **不含 `unknown_batch_id`（LEDGER_GENERATED）** |
| RECONCILE | `kind, aid, resource, reservation_id, unknown_batch_id, unknown_qty, confirmed_qty` | `unknown_batch_id` 此处**由调用方传入** → CALLER_INPUT |

**规则**：指纹**只**由 CALLER_INPUT 字段构成。Ledger 生成的 ID 不得要求调用方在首次请求时提供。

### 7.2 `kind` 必须进指纹域（P1-2）

- 同 `operation_id` 不得跨 kind（C6 单独检查）；
- 不同 kind 必须得到**不同请求域**（防 `RESERVE(O1,qty=5)` 与 `CONSUME(O1,qty=5)` 指纹相撞）；
- 重试必须稳定：同 kind 同参数 → 同指纹。

**跨 kind 冲突测试**：`RESERVE(O9,5)` 后 `CONSUME(O9,5)` → 指纹不同 → `ID_CONFLICT`（不是幂等返回）。

### 7.3 规范化编码

```
fp_input = "v1"
for (name, value) in ordered_fields:
    v = encode(value); fp_input += f"|{name}={len(v.encode('utf-8'))}:{v}"
fingerprint = sha256(fp_input.encode("utf-8")).hexdigest()
```

固定顺序、`None` 编码为空值（长度 0）、UTF-8 原样、整数无前导零、枚举小写、布尔 `0/1`、未知字段拒绝、版本变更走 `v2`。

### 7.4 自动生成 ID 的幂等返回

| 事件 | Ledger 生成的 ID | 首次响应 | 重试（同 op + 同指纹） |
|---|---|---|---|
| RESERVE | `reservation_id` | 返回 | **返回同一个** `reservation_id` |
| TRANSFER | `target_reservation_id` | 返回 | **返回同一个**（不新建目标预留） |
| MARK_UNKNOWN | `unknown_batch_id` | 返回 | **返回同一个**（不重复标记） |

**时序（MARK_UNKNOWN）**：

```
首次：CALLER → MARK_UNKNOWN(op=M1, aid, res, bucket=reserved, qty=3)
      LEDGER → 标记 3；生成 U1；返回 {ok, unknown_batch_id: "U1"}
重试：CALLER → MARK_UNKNOWN(op=M1, 同参数)          ← 指纹相同（不含 U1）
      LEDGER → 命中幂等索引 → 返回 {ok, unknown_batch_id: "U1"}   ← 同上
```

**时序（TRANSFER）**：

```
首次：CALLER → TRANSFER(op=T1, src=res1, target=perception, qty=3)
      LEDGER → 源 tout+=3、新建目标 res2；返回 {ok, target_reservation_id: "res2"}
重试：CALLER → TRANSFER(op=T1, 同参数)              ← 指纹不含 target_reservation_id
      LEDGER → 命中 → 返回 {ok, target_reservation_id: "res2"}    ← 不新建
```

### 7.5 gen 与 operation_id 的关系（018 新增）

#### 7.5.1 先定语义，再定是否进指纹

`operation_id` 表示**一次业务状态变更的意图**（"我要从 r1 消费 2"）。
`gen` 表示**这次操作当时的授权上下文**（"我在第 5 代际下提的"）。

意图不随代际改变，上下文会。**因此 `gen` 不进指纹**（与 `at_us`、`event_id` 同类：上下文字段）。

#### 7.5.2 但"拒绝"必须分两类，否则会永久锁死

若把"因代际过期被拒"也写进首次结果索引，那么代际更新后重试会永远返回那条旧拒绝——操作被永久锁死，而它从未在**业务层面**被裁过。

| 类别 | 判据 | 是否进 `result_index` | 重试行为 |
|---|---|---|---|
| **业务拒绝 BUSINESS** | `insufficient` / `invalid_qty` / `pool_denied` / `over_consume` / `over_release` / `illegal_source` / `no_unknown_to_reconcile` | ✅ 进 | 返回**同一拒绝** |
| **操作冲突 ID_CONFLICT** | `id_conflict` | ❌ **不进**（归 `conflict_log`） | 不覆盖原结果 |
| **上下文拒绝 CONTEXT** | `stale_gen` / `gen_expired` / `rate_limited` / `coordinator_unavailable` | ❌ **不进** | 换新 gen 后**正常执行** |

**020 更正**：018/019 的 BUSINESS 列表里**混入了 `id_conflict`**（见 §8.2 又把它单列）。三类**互斥**，`id_conflict` **只属 ID_CONFLICT**：

| 类 | 唯一归属日志 | 是否固化业务结果 |
|---|---|---|
| BUSINESS | `result_index` | ✅ 固化首次业务拒绝 |
| CONTEXT | `context_log` | ❌ 不固化（意图未被裁） |
| ID_CONFLICT | `conflict_log` | ❌ 不固化（原操作已有结果） |

#### 7.5.3 四条规则

1. `gen ∉ fingerprint`；
2. 同 op + 同指纹 + 同 gen：命中所属类别（业务拒绝 → 同拒绝；上下文拒绝 → 可重试）；
3. 同 op + 同指纹 + **不同 gen**：视为**同一意图的再次尝试**——若此前是上下文拒绝，则正常执行；若此前已 APPLIED，则返回首次成功结果（不重复生效）；
4. 若业务条件变了（数量、资源、桶、目标…），**必须换新 `operation_id`**，否则 `ID_CONFLICT`。

**同一 operation_id 允许跨代际继续使用的前提**：它**从未产生业务结果**（既没 APPLIED，也没有业务拒绝）。

#### 7.5.4 五组案例

| # | 序列 | 期望 | 说明 |
|---|---|---|---|
| G1 | `CONSUME(O1,2)` @gen=5 → **业务拒绝** `insufficient` → 同 op @gen=6 重试 | 返回**同一** `insufficient` | 业务结果已固化 |
| G2 | `CONSUME(O2,2)` @gen=4 → **上下文拒绝** `stale_gen` → @gen=5 重试 | **正常执行**，consumed 增加 | 意图未被裁 |
| G3 | `CONSUME(O3,2)` @gen=5 APPLIED → @gen=6 同 op 重试 | 返回首次结果，**不重复扣减** | 幂等优先于代际 |
| G4 | `CONSUME(O4,2)` @gen=5 → 同 op 但 qty=3 @gen=6 | `ID_CONFLICT` | 参数变了 = 新意图 |
| G5 | `RESERVE(O5,5)` @gen=5 上下文拒绝 → 换新 op `O6` @gen=5 | 两者独立，互不去重 | 换 op 就换意图 |

### 7.6 幂等测试（I1–I9）



| # | 序列 | 期望 |
|---|---|---|
| I1 | `RESERVE(O1,5)` ×2 | 同 `reservation_id`，`reserved=5` |
| I2 | `CONSUME(O2,2)` ×2 | `consumed=2` |
| I3 | `CONSUME(O2,2)`→`(O2,3)` | `ID_CONFLICT` |
| I4 | `CONSUME(O2,aid=motion)`→`(O2,aid=task)` | `ID_CONFLICT` |
| I5 | `RESERVE(O3,pool=normal)`→`(O3,pool=safety)` | `ID_CONFLICT` |
| I6 | `TRANSFER(T1,target=perception)`→`(T1,target=task)` | `ID_CONFLICT`；目标不新建第二个 |
| I7 | `RECONCILE(R1,cq=2)`→`(R1,cq=1)` | `ID_CONFLICT` |
| I8 | **跨 kind**：`RESERVE(O9,5)`→`CONSUME(O9,5)` | `ID_CONFLICT`（指纹含 kind，必不同） |
| I9 | `MARK_UNKNOWN(M1,3)` ×2 | 返回同 `unknown_batch_id`，`unknown` 不翻倍 |

### 7.7 拒绝分类 × 重建测试（019 新增，R5–R10）

| # | 序列 | 重建后 `result_index` | 其他日志 | 数量效果 |
|---|---|---|---|---|
| **R5** | `CONSUME(O1,2)`@gen4 → `CONTEXT(stale_gen)` → @gen5 同 op APPLIED → rebuild | `O1 = APPLIED` | `context_log` 1 条 | 只算一次（APPLIED） |
| **R6** | `CONSUME(O2,2)`@gen3 → `CONTEXT(gen_expired)` → @gen5 APPLIED → rebuild | `O2 = APPLIED` | `context_log` 1 条 | 只算一次 |
| **R7** | `CONSUME(O3,2)`@gen5 → `BUSINESS(insufficient)` → @gen6 重试 → rebuild | `O3 = BUSINESS_REJECTED:insufficient` | — | 无（被拒） |
| **R8** | `CONSUME(O4,2)`@gen5 APPLIED → @gen6 同 op 重试 → rebuild | `O4 = APPLIED`（首次） | `anomalies`: duplicate_replay | 只算一次 |
| **R9** | `CONSUME(O5,2)` APPLIED → `CONSUME(O5,3)` → `ID_CONFLICT` → rebuild | `O5 = APPLIED`（**未被覆盖**） | `conflict_log` 1 条 | 只算一次 |
| **R10** | APPLIED 之后又出现同 op 的 `CONTEXT` 拒绝（人为构造） → rebuild | `O5 = APPLIED`（**不被覆盖**） | `context_log` 1 条 | 不受影响 |

**R5/R6 是 018 的真 bug**：那时 rebuild 把所有 REJECTED 都塞进 `result_index`，于是"代际过期"会被固化成永久拒绝，后续 APPLIED 反而进不去。


---

## 8. 重建：三索引模型（P0-2）

### 8.1 三个独立结构

| 结构 | 内容 | 谁写入 | 会被覆盖？ |
|---|---|---|---|
| `result_index[op_id]` | `(fingerprint, outcome)`，**首次业务结果**（APPLIED 或 BUSINESS_REJECTED） | 首个产生业务结果的记录 | **永不覆盖**（`setdefault`） |
| `context_log[]` | 上下文拒绝审计（`stale_gen` / `gen_expired` / `rate_limited` / `coordinator_unavailable`） | CONTEXT_REJECTED | 追加；**不进索引** |
| `conflict_log[]` | `operation_id` 冲突审计 | ID_CONFLICT | 追加；**不进索引** |
| `anomalies[]` | 重建期发现的重复/矛盾 | rebuild | 追加 |

**019 新增 `context_log`**：018 只分了"进索引 / 冲突日志"，把上下文拒绝挤在索引里，与 §7.5 矛盾。现在四类记录各有归处。

### 8.2 拒绝分类在 Event 上的表示

`kind=REJECTED` 的事件**必须**带 `rejection_class`，且与 `reason` 一致（由账本填写，重建时校验）：

| `rejection_class` | `reason` 取值 | 进 `result_index` | 归入 |
|---|---|---|---|
| `BUSINESS` | `insufficient` / `invalid_qty` / `pool_denied` / `over_consume` / `over_release` / `illegal_source` / `no_unknown_to_reconcile` | ✅（作为首次业务结果） | `result_index` |
| `CONTEXT` | `stale_gen` / `gen_expired` / `rate_limited` / `coordinator_unavailable` | ❌ | `context_log` |
| `ID_CONFLICT` | `id_conflict` | ❌ | `conflict_log` |

**校验规则（C6 附加）**：`rejection_class` 与 `reason` 必须匹配上表；不匹配 → 记 `anomalies`，且**不改变索引**。

### 8.3 rebuild 伪代码（021 定稿：先校验原始顺序，不排序）

```python
def rebuild(events_in_append_order):
    # ---- 阶段一：校验原始追加序列（绝不排序）----
    seq_broken = False
    for i, e in enumerate(events_in_append_order):
        if e.ledger_seq != i + 1:                    # 位序必须与序号严格对应
            anomalies.append(("ledger_seq_not_in_append_order", i, e.ledger_seq))
            seq_broken = True                        # 只记录，不重排、不修补
    if seq_broken:
        return FAIL(anomalies)                       # ← 数据已损坏，拒绝出具任何结论

    # ---- 阶段二：按原始顺序派生（此时 seq 已证明连续且有序）----
    state = empty_state()
    result_index, context_log, conflict_log = {}, [], []
    for e in events_in_append_order:                 # 不排序，直接按物理顺序
        if e.kind == "REJECTED":
            cls = e.rejection_class
            if cls == "ID_CONFLICT":
                conflict_log.append(e)
            elif cls == "CONTEXT":
                context_log.append(e)
            elif cls == "BUSINESS":
                result_index.setdefault(e.operation_id,
                                        (e.fingerprint, "BUSINESS_REJECTED:" + e.reason))
            else:
                anomalies.append(("bad_rejection_class", e.event_id))
            continue                                 # 任何 REJECTED 都不改数量

        prev = result_index.get(e.operation_id)
        if prev is None:
            apply(e, state)                          # ← 唯一改数量的地方
            result_index[e.operation_id] = (e.fingerprint, "APPLIED:" + e.event_id)
        else:
            fp0, _ = prev
            anomalies.append(("duplicate_replay" if fp0 == e.fingerprint else "replay_conflict",
                              e.event_id))
    return PASS(state, result_index, context_log, conflict_log, anomalies)
```

**021 的关键修正**：020 先 `sorted(...)` 再查连续性——**排序会把乱序洗掉**，于是"输入被篡改"这个事实永远发现不了。021 改为：

1. **不排序**，直接按传入的物理追加顺序遍历；
2. 逐位校验 `e.ledger_seq == i + 1`；任何不匹配 → **阶段一就 FAIL**，不再进入派生；
3. 阶段二才做业务派生，此时顺序已证明正确。

**为什么不能"排序后再校验"**：`[seq2, seq1]` 排序后变成 `[seq1, seq2]`，看起来完全合法，但它的**追加历史是坏的**（可能是丢了一条、或有人重写了顺序）。账本的价值在于"能证明过去发生了什么"，排序会摧毁这个证明。

### 8.3.1 `ledger_seq` 分配与追加必须是原子操作

| 规则 | 内容 |
|---|---|
| ① 分配 | `seq = next_seq`（只读，不预占） |
| ② 追加 | 成功后**才** `next_seq += 1` |
| ③ 失败 | 追加抛异常 → `next_seq` **不变**，不留下"号被吃掉但没有事件"的空洞 |
| ④ 被拒也占号 | `REJECTED` 事件同样追加，同样占用一个 `ledger_seq` |
| ⑤ 单临界区 | ①②必须在同一段不可中断的代码里（单线程仿真即"无 yield 的一段"） |

**禁止**：先 `next_seq += 1` 再追加——一旦追加失败就产生永久空洞，后续重建必然判 FAIL。



### 8.4 事件顺序：`ledger_seq` 是唯一权威（020 引入，021 修正校验方式）

#### 8.4.1 为什么不能按 `(at_us, event_id)` 排序

| 字段 | 语义 | 能否定序 |
|---|---|---|
| `at_us` | 仿真时间，**可重复**（同一时刻多条事件） | ❌ 同 `at_us` 内无法定序 |
| `event_id` | 全局唯一标识（如 `ev-7f3a`） | ❌ 唯一 ≠ 有序（字符串序与追加序无关） |
| **`ledger_seq`** | **Ledger 追加时生成的连续整数 1,2,3…** | ✅ **严格单调，等同追加顺序** |

018/019 用 `sorted(key=(at_us, event_id))`，在同一 `at_us` 下靠 `event_id` 字典序兜底——**这是错的**：`ev-9` 可能晚于 `ev-10` 追加，排序结果与真实发生顺序相反，进而把"先拒后成"重建成"先成后拒"，业务结论翻转。

#### 8.4.2 规则

| # | 规则 |
|---|---|
| 1 | `ledger_seq` 由 **Ledger 生成**，调用方不得提供 |
| 2 | 每条**成功追加**的事件获得唯一 `ledger_seq` |
| 3 | 严格单调递增，从 1 开始，步长 1（不允许空洞） |
| 4 | 重建**按原始追加顺序逐位校验 `seq == i+1`**，然后**按同一顺序派生**；**禁止排序**（021 更正：020 曾写"按 ledger_seq 排序"，与本条冲突） |
| 5 | `at_us` 保留为仿真时间，不再承担排序职责 |
| 6 | `event_id` 只作唯一标识，**不要求有序** |
| 7 | 重建必须检查：**重复序号 / 缺失序号 / 乱序**，任一违反 → `anomalies` + 整体判 **FAIL** |
| 8 | 被拒操作同样占据一个 `ledger_seq`（它也追加了记录） |

**关键约束**：重建**不得**自行重排出与原始追加顺序不同的业务结果。用 `ledger_seq` 定序即可保证这一点——因为 `ledger_seq` 就是追加顺序本身。

#### 8.4.3 六组顺序案例（含 `result_index`、各日志、数量、判定）

> **凡标"局部展示"的案例（O1–O5）只截取了相关事件**，真实测试必须提供**完整事件序列**（含前置的 RESERVE 等），否则 `ledger_seq` 从 2 起会直接撞 C14 而 PASS 可能被误读为"逻辑对"。**不允许用截取片段绕过 C14。**

设初始 `P_n=80, reserved=0, consumed=0`；预留 `S` 已存在 `r=5`（`ledger_seq=1` 的 RESERVE 之外，本组只列后续事件）。

**案例 O1（局部展示）：同一 `at_us`，CONTEXT_REJECTED → APPLIED**

| 原始追加 | seq | at_us | 事件 | class |
|---|---|---|---|---|
| 1 | 10 | 500 | `CONSUME(O1,2)` | CONTEXT(`stale_gen`) |
| 2 | 11 | 500 | `CONSUME(O1,2)` | —（APPLIED） |

| 项 | 结果 |
|---|---|
| 重建顺序 | 10 → 11（同 O1，seq 决定） |
| `result_index` | `O1 = APPLIED:ev-11` |
| `context_log` | 1 条（seq 10） |
| 数量 | `consumed = 2`（只算一次） |
| 判定 | **PASS** |

若错误地按 `(at_us, event_id)` 且 `ev-11 < ev-10`（字典序），顺序会颠倒 → 先 APPLIED 后 CONTEXT → 仍 PASS 但日志语义错。**用 seq 就没有这个问题。**

**案例 O2（局部展示）：同一 `at_us`，APPLIED → 重复请求**

| 原始追加 | seq | at_us | 事件 |
|---|---|---|---|
| 1 | 20 | 700 | `CONSUME(O2,2)` APPLIED |
| 2 | 21 | 700 | `CONSUME(O2,2)` 同指纹重试 |

| 项 | 结果 |
|---|---|
| `result_index` | `O2 = APPLIED:ev-20`（首次） |
| `anomalies` | 1 条 `duplicate_replay`（seq 21） |
| 数量 | `consumed = 2` |
| 判定 | **PASS** |

**案例 O3（局部展示）：同一 `at_us`，APPLIED → ID_CONFLICT**

| 原始追加 | seq | at_us | 事件 |
|---|---|---|---|
| 1 | 30 | 900 | `CONSUME(O3,2)` APPLIED |
| 2 | 31 | 900 | `CONSUME(O3,3)` → `ID_CONFLICT` |

| 项 | 结果 |
|---|---|
| `result_index` | `O3 = APPLIED:ev-30`（**未被覆盖**） |
| `conflict_log` | 1 条（seq 31） |
| 数量 | `consumed = 2` |
| 判定 | **PASS** |

**案例 O4：`ledger_seq` 重复**

| 原始追加 | seq | 事件 |
|---|---|---|
| 1 | 40 | `CONSUME(O4,1)` APPLIED |
| 2 | **40** | `CONSUME(O4,1)` APPLIED |

| 项 | 结果 |
|---|---|
| `anomalies` | `ledger_seq_not_in_append_order(i=1, seq=40)`，**阶段一即 FAIL** |
| `result_index` | 只保留首个；第二条按 `anomalies` 处理 |
| 数量 | `consumed = 1`（不重复） |
| 判定 | **FAIL**（序号完整性破） |

**案例 O5：`ledger_seq` 缺口（50 → 52）**

| 原始追加 | seq | 事件 |
|---|---|---|
| 1 | 50 | `CONSUME(O5,1)` APPLIED |
| 2 | **52** | `CONSUME(O5,1)` APPLIED（缺 51） |

| 项 | 结果 |
|---|---|
| `anomalies` | `ledger_seq_not_in_append_order(i=1, seq=52)`，**阶段一即 FAIL** |
| 数量 | `consumed = 1`（不重复） |
| 判定 | **FAIL**（缺口说明有事件丢失或被篡改，账本不再可信） |

**为什么缺口必须判 FAIL 而不是"跳过继续"**：缺一条 seq 意味着重建看到的世界与真实世界不同——任何从中推出的结论（守恒、幂等）都不再有保证。

**案例 O6（021 新增）：原始输入乱序 —— 排序不得掩盖**

| 项 | 内容 |
|---|---|
| 传入顺序（物理追加） | `[seq=2, seq=1]` |
| 位序校验 | `i=0: seq=2 ≠ 1` → 立即命中 |
| 若"先排序再校验" | 会得到 `[seq1, seq2]`，**看起来完全合法** |
| 正确处置 | **阶段一 FAIL**，`anomalies: ledger_seq_not_in_append_order(0, 2)`；**不进入派生** |
| 判定 | **FAIL** |

**这条就是 021 要修的核心**：排序会把"追加历史坏了"这个事实洗成"一切正常"。账本的价值是能证明过去发生了什么，排序会摧毁这个证明。




### 8.5 四组重建测试（P0-2 要求）

| # | 序列 | 重建后 `result_index` | `conflict_log` | 数量效果 |
|---|---|---|---|---|
| R1 | `CONSUME(O5,2)` 生效 → `CONSUME(O5,3)` 得 ID_CONFLICT | `O5=(fp(qty=2), APPLIED)` | 1 条 | 只算一次 |
| R2 | `RESERVE(O6,5)` 被拒（insufficient）→ 重建 | `O6=(fp, REJECTED:insufficient)` | 0 | 无 |
| R3 | 同 op 同指纹重试 | 首次结果不变 | 0 | 只算一次 |
| R4 | 同 op 异指纹重试 | 首次结果不变 | 0（异指纹走 result_index 冲突路径，记 `anomalies`） | 只算一次 |

**R2 的意义**：被拒的重试必须**返回同一个拒绝**，不能因为后来容量够了就重新执行——这就是 016 里"重建跳过 REJECTED"导致的 bug。

---

## 9. 守恒检查器 C1–C13（017 更新）

| 编号 | 条件 | 正常案例 | 负控制 | 结果 |
|---|---|---|---|---|
| C1a | 消耗型 `reserved+consumed+unknown ≤ capacity` | 示例 A `0+3+0=3≤80` | consumed 记 81 | PASS/FAIL |
| C1b | 占用型 `reserved+occupied+unknown ≤ capacity` | 示例 B `2+1+0=3≤80` | occupied 79 且 r=5 | PASS/FAIL |
| C2 | `available ≥ 0` | 示例 A `77` | 超额 → -1 | PASS/FAIL |
| **C2b** | **池级四个余额字段逐个非负**（`available` / `reserved` / `consumed` / `unknown`）— 026 新增；**C2 语义保持仅覆盖 available，未被改写** | 示例 A 全 ≥0 | `reserved=-5, consumed=+5`（总量仍守恒） | PASS/FAIL |
| C3a | 消耗型 `avail+r+c+u == capacity` | `77+0+3+0=80` | 删一条 RELEASE | PASS/FAIL |
| C3b | 占用型 `avail+r+o+u == capacity` | `77+2+0+1+0=80` | 只减 occupied | PASS/FAIL |
| **C3c** | **`qty == r+o+c+u+rel+tout`** | 示例 G 源 `5=2+0+0+0+0+3` | 016 的旧式（无 tout）→ `5≠2` | PASS/FAIL |
| **C4** | held 可溯源（018：**两种创建来源**）：① 创建记录唯一（RESERVE 或 TRANSFER 目标侧，不得重复）② 类型与 origin/parent 匹配 ③ 后续事件继承 origin ④ 转移需父预留存在且转出量充足 ⑤ 父可已终结 | 示例 G 目标由 TRANSFER 创建、parent 指回源 | 目标无 `parent_reservation_id`；或同一预留被 RESERVE 与 TRANSFER 同时声明创建 | PASS/FAIL |
| **C5a** | `CONSUME.gen ≥ res.created_gen`，且 `res.created_gen` = 创建记录的 gen（RESERVE.gen 或 TRANSFER.gen） | 同代际消费 | 旧 gen 消费新 gen 目标预留 | PASS/FAIL |
| **C5b** | `TRANSFER.gen ≥ source.created_gen` | 同代际转移 | 旧 gen 转移新 gen 预留 | PASS/FAIL |
| **C5c** | 目标预留的 `created_gen = TRANSFER.gen`；其后 `CONSUME.gen ≥ TRANSFER.gen` | 同代际 | 用 TRANSFER 之前的 gen 消费目标 | PASS/FAIL |
| C6 | 同 op 不重复生效、不跨 kind | I1 | 同 op 先 RESERVE 后 CONSUME | PASS/FAIL |
| C7 | `event_id` 唯一 | 正常 | 复制事件 | PASS/FAIL |
| C8 | 状态派生合法（§3.5） | 示例 E `IN_USE` | occupied>0 标 RELEASED | PASS/FAIL |
| **C9** | TRANSFER：源 `tout += q`、目标 `reserved = q`、池 `reserved` 不变、`Σheld` 不变、同 class | 示例 G 三层 | 只减源不加 tout → C3c 先红 | PASS/FAIL |
| C10 | 同 `unknown_batch_id` 只成功对账一次 | 示例 C | I8 两次对账 | PASS/FAIL |
| C11 | 同 op 指纹一致；异指纹 `ID_CONFLICT` | I3 | 异指纹当幂等 | PASS/FAIL |
| C12 | RELEASE 来源合法（reserved/occupied） | 示例 A | `from=unknown` | PASS/FAIL |
| C13 | UNKNOWN 只经 RECONCILE 退出 | 示例 C/D | 时间推进自减 | PASS/FAIL |
| **C14** | **事件顺序完整性（021）**：① **原始追加顺序**逐位校验 `seq == i+1`（**不排序**）② `ledger_seq` 连续、唯一、严格递增 ③ 阶段一失败则拒绝派生 | O1–O3 连续 | O4 重复 / O5 缺口 / **O6 原始乱序** | PASS/FAIL |

**C9 与 C3c 的关系**：C9 查"转移本身守恒"，C3c 查"源预留恒等"。016 的 bug 会先撞 C3c（源侧桶和小于 qty），C9 只看到"池级没变"因此**不报警**——这正是当初漏掉的原因，017 用 C3c 兜住。

---

## 10. 第一阶段范围

| 项 | 内容 |
|---|---|
| 实现资源 | `cpu`、`bus`（消耗型） |
| 占用型 `ram`/`slot` | 仅设计，`NOT_IMPLEMENTED_PHASE1` |
| TRANSFER | 仅消耗型 `reserved → reserved`；占用型 `NOT_IMPLEMENTED_PHASE1` |
| UNKNOWN 出口 | 仅 `RECONCILE` |
| 持久化 / 崩溃恢复 | 无 |

---

## 11. 未决

| # | 事项 |
|---|---|
| D20 | `UNKNOWN_TTL`（仅告警） |
| D21 | `REJECTED` 是否计入 `records`/`trace_hash`（建议计入） |
| D22 | C 编号是否并入 R 编号 |
| D34 | 消耗型未用预留到期：作废 or 退回 |
| D35 | 占用型终止占用确认（随占用型延后） |
| D36 | 指纹字段版本化策略（建议加字段即 `v2`） |
| **D37** | `CLOSED_MIXED` 是否需要进一步拆成"转出+归还"的明细事件（当前只给终态标签） |
| **D38**（018） | 拒绝分类表是否完备：新增拒绝原因（如 `overflow`、`budget_lock`）应归"业务"还是"上下文" |
| **D40**（020） | `ledger_seq` 是否需要跨进程持久（当前进程内从 1 起；重启后旧账不可比） |
