# HARA Resource Ledger 详细设计（SPEC）

> 日期：2026-11-29（**017 修订**）
> 状态：**设计稿，未实施**。基线见 `HARA-BASELINE-FREEZE.md`。
> 定位：取代现有两个互不相通的计数器（`agents.ResourceRegistry` 与 `risk.LeaseManager.leases`）。

**017 修订摘要**：016 的三处协议矛盾——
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
    event_id: str                 # LEDGER_GENERATED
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
    origin_request_id: str | None          # 017 新增：溯源根
    parent_reservation_id: str | None      # 017 新增：TRANSFER 目标的来源预留
    reason: str
    at_us: int
```

### 4.1 `origin_request_id` 的生成与继承（P0-4）

| 事件 | `origin_request_id` | `parent_reservation_id` |
|---|---|---|
| RESERVE | = 本事件的 `operation_id`（**自生根**） | `None` |
| CONSUME / RELEASE / MARK_UNKNOWN / RECONCILE | 继承其 `reservation_id` 的 `origin_request_id` | 继承 |
| TRANSFER（源侧记录） | 源的 `origin_request_id` | `None` |
| TRANSFER（目标预留创建） | = 本 TRANSFER 的 `operation_id`（**新根**） | **= 源 `reservation_id`** |

**为什么目标要开新根而不是继承**：目标预留在业务上是"另一份额度"，它的持有者、用途、到期都可能不同。用 `parent_reservation_id` 保留来源链，比强行继承更可审计。

### 4.2 C4 的检查规则（017 明确）

```
C4(state): 对每个 held 单位（按桶计），必须满足：
  1. 该预留存在一条 RESERVE，且 origin_request_id == 该 RESERVE 的 operation_id
  2. 该预留的每条后续事件 origin_request_id 与 RESERVE 一致
  3. 若该预留由 TRANSFER 创建：必须存在 parent_reservation_id，且父预留存在
  4. 若父预留已被 `transferred_out_total` 覆盖，则计为合法链（不要求父仍存活）
```

**负控制**：手工写一条 `CONSUME` 但 `origin_request_id` 指向不存在的 RESERVE → C4 红。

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

### 7.5 八组幂等测试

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

---

## 8. 重建：三索引模型（P0-2）

### 8.1 三个独立结构

| 结构 | 内容 | 谁写入 | 会被覆盖？ |
|---|---|---|---|
| `result_index[op_id]` | `(fingerprint, outcome)`，**首次结果** | 第一个对该 op 生效的**非冲突**记录 | **永不覆盖**（`setdefault`） |
| `conflict_log[]` | 每次 `ID_CONFLICT` 的审计记录（含 `of_op`、冲突指纹） | ID_CONFLICT 记录 | 追加，不改索引 |
| `anomalies[]` | 重建期发现的重复/矛盾 | rebuild 过程 | 追加 |

**关键**：`ID_CONFLICT` 的 REJECTED 记录**不进 `result_index`**，因此不可能覆盖原 APPLIED。

### 8.2 rebuild 伪代码（017 定稿）

```python
def rebuild(events):
    state = empty_state()
    result_index = {}        # op_id -> (fp, outcome)
    conflict_log, anomalies = [], []

    for e in sorted(events, key=(at_us, event_id)):
        if e.kind == "REJECTED":
            if e.reason == "id_conflict":
                conflict_log.append(e)                    # 不改索引、不改状态
            else:
                result_index.setdefault(e.operation_id,
                                        (e.fingerprint, "REJECTED:" + e.reason))
            continue                                      # 不产生数量效果

        prev = result_index.get(e.operation_id)
        if prev is None:
            apply(e, state)                               # ← 唯一改数量的地方
            result_index[e.operation_id] = (e.fingerprint, "APPLIED:" + e.event_id)
        else:
            fp0, _ = prev
            if fp0 == e.fingerprint:
                anomalies.append(("duplicate_replay", e.event_id))
            else:
                anomalies.append(("replay_conflict", e.event_id))
            # 两种情况都不 apply

    check_C1_to_C13(state, result_index, anomalies)
    return state, result_index, conflict_log, anomalies
```

### 8.3 四组重建测试（P0-2 要求）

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
| C3a | 消耗型 `avail+r+c+u == capacity` | `77+0+3+0=80` | 删一条 RELEASE | PASS/FAIL |
| C3b | 占用型 `avail+r+o+u == capacity` | `77+2+0+1+0=80` | 只减 occupied | PASS/FAIL |
| **C3c** | **`qty == r+o+c+u+rel+tout`** | 示例 G 源 `5=2+0+0+0+0+3` | 016 的旧式（无 tout）→ `5≠2` | PASS/FAIL |
| **C4** | held 可溯源：`origin_request_id` 一致；TRANSFER 目标需 `parent_reservation_id` 且父存在 | 示例 G 目标有 parent | 手工 CONSUME 指向不存在 RESERVE | PASS/FAIL |
| C5 | `CONSUME.gen ≥ RESERVE.gen` | 同代际 | 旧 gen 消费 | PASS/FAIL |
| C6 | 同 op 不重复生效、不跨 kind | I1 | 同 op 先 RESERVE 后 CONSUME | PASS/FAIL |
| C7 | `event_id` 唯一 | 正常 | 复制事件 | PASS/FAIL |
| C8 | 状态派生合法（§3.5） | 示例 E `IN_USE` | occupied>0 标 RELEASED | PASS/FAIL |
| **C9** | TRANSFER：源 `tout += q`、目标 `reserved = q`、池 `reserved` 不变、`Σheld` 不变、同 class | 示例 G 三层 | 只减源不加 tout → C3c 先红 | PASS/FAIL |
| C10 | 同 `unknown_batch_id` 只成功对账一次 | 示例 C | I8 两次对账 | PASS/FAIL |
| C11 | 同 op 指纹一致；异指纹 `ID_CONFLICT` | I3 | 异指纹当幂等 | PASS/FAIL |
| C12 | RELEASE 来源合法（reserved/occupied） | 示例 A | `from=unknown` | PASS/FAIL |
| C13 | UNKNOWN 只经 RECONCILE 退出 | 示例 C/D | 时间推进自减 | PASS/FAIL |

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
