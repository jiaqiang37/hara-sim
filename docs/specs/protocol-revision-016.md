# HARA 协议修订记录 016

> 日期：2026-11-29
> 范围：reservation 分桶、RECONCILE 状态、指纹规范化、UNKNOWN 出口、TRANSFER 范围、REJECTED 重建、C1–C13 复核
> 性质：**设计修订，未实施任何代码**。前置包：`docs/packages/015-20261129.md`

---

## 0. 一句话

015 用一个半成品公式 `qty − consumed − released` 代替分桶，对占用型直接算错（示例 B 得 0，实际剩 2）。016 改为**五桶 + 逐预留守恒等式**，并闭合六处协议缺口。

---

## 1. 015 的问题原文（保留）

| 位置 | 原文 | 问题 |
|---|---|---|
| Ledger §3 | `reservation_remaining = qty − consumed_from_it − released_from_it` | 占用型的 CONSUME 进的是 `occupied` 而不是 `consumed`；`RELEASE(from=occupied)` 减的也是 `occupied`。两笔都不在"从 qty 扣掉"的语义里 |
| Ledger §8 示例 B | `RESERVE 5 → CONSUME 3 → RELEASE(from=occupied) 2`，实际 `reserved=2, occupied=1` | 公式算 `5−3−2=0`，与实际 2 不符 |
| Ledger §4.6 | `RECONCILE: UNKNOWN → ACTIVE（若 confirmed>0）` | 对消耗型不成立：确认消耗 2 后状态应是 `EXHAUSTED`，不是 `ACTIVE` |
| Ledger §7.3 | 指纹只含 6 个字段 | 缺 `aid`、`pool`、`target_reservation_id`、`unknown_qty`、`confirmed_qty`、`unknown_batch_id` |
| Ledger §6 / C13 | C13 说 unknown 可经"显式 RELEASE"减少 | RELEASE 定义里根本没有 `from=unknown` |
| Ledger §4.4 | 允许占用型从 `occupied` 转移 | 目标侧得到的是预留还是占用**未定义** |
| Ledger §10 | `rebuild` 跳过 `REJECTED` | 与"被拒重试返回首次结果"冲突：重建后索引丢了，条件变化即重放 |

---

## 2. P0-1：五桶与恒等式

### 2.1 五个桶（逐预留）

| 桶 | 谁加 | 谁减 |
|---|---|---|
| `reserved_remaining` | RESERVE | CONSUME、RELEASE(reserved)、MARK_UNKNOWN(reserved) |
| `occupied_remaining` | CONSUME(占用型)、RECONCILE 确认 | RELEASE(occupied)、MARK_UNKNOWN(occupied) |
| `consumed_total` | CONSUME(消耗型)、RECONCILE 确认 | **永不减** |
| `unknown_remaining` | MARK_UNKNOWN | RECONCILE |
| `released_total` | RELEASE、RECONCILE 退回 | **永不减**；不计入容量 |

### 2.2 恒等式（替代 015 的错公式）

```
qty == reserved_remaining + occupied_remaining + consumed_total
       + unknown_remaining + released_total
```

**任何事件只是在桶间搬运**，没有桶能凭空增减。这是 016 的地基。

### 2.3 示例 B 重推（015 算错的那个）

| 步 | 事件 | avail | reserved | occupied | held | 逐预留 r/o/c/u/rel | 状态 |
|---|---|---|---|---|---|---|---|
| 0 | — | 80 | 0 | 0 | 0 | — | — |
| 1 | RESERVE 5 | 75 | 5 | 0 | 5 | 5/0/0/0/0 | ACTIVE |
| 2 | CONSUME(激活) 3 | 75 | 2 | 3 | 5 | 2/3/0/0/0 | IN_USE |
| 3 | RELEASE(2, from=occupied) | 77 | 2 | 1 | 3 | 2/1/0/0/2 | IN_USE |

恒等：`5 = 2+1+0+0+2` ✓；池级：`77+2+0+1+0 = 80` ✓
`reserved=2`、`occupied=1`、`released_total=2` —— 与指令要求一致。

### 2.4 示例 A 重推（消耗型）

| 步 | 事件 | avail | reserved | consumed | held | 逐预留 | 状态 |
|---|---|---|---|---|---|---|---|
| 1 | RESERVE 5 | 75 | 5 | 0 | 5 | 5/0/0/0/0 | ACTIVE |
| 2 | CONSUME 2 | 75 | 3 | 2 | 3 | 3/0/2/0/0 | PARTIALLY_USED |
| 3 | CONSUME 1 | 75 | 2 | 3 | 2 | 2/0/3/0/0 | PARTIALLY_USED |
| 4 | RELEASE(2, reserved) | 77 | 0 | 3 | **0** | 0/0/3/0/2 | EXHAUSTED |

`consumed=3` **永不回 available**；恒等 `5=0+0+3+0+2` ✓

### 2.5 状态改为派生（消除"状态与数量矛盾"）

`reservation_status` **不存字段**，按优先级派生：

`UNKNOWN`（u>0）→ `IN_USE`（o>0）→ `PARTIALLY_USED`（r>0 且有动过）→ `ACTIVE`（r=qty）→ `EXHAUSTED`（r=0,o=0,u=0,c>0）→ `RELEASED`（r=0,o=0,u=0,c=0,rel>0）

于是："有 occupied 不可能是 RELEASED"、"有 unknown 不可能是终态"在结构上成立，不需要额外检查。

---

## 3. P0-2：RECONCILE 闭合

### 3.1 参数改名

| 旧 | 新 | 含义 |
|---|---|---|
| `q` | `unknown_qty` | 本批 unknown 总量 |
| `confirmed` | `confirmed_qty` | 确认发生的量 |
| — | `returned_qty = unknown_qty − confirmed_qty` | 退回 available 的量 |

前置：`0 ≤ confirmed_qty ≤ unknown_qty`，且**必须指定 `unknown_batch_id`**。

### 3.2 按类别

| | 消耗型 | 占用型 |
|---|---|---|
| 变化 | `unknown→consumed + available` | `unknown→occupied + available` |
| 状态 | 派生：`r=0,o=0,u=0,c>0` → **EXHAUSTED** | 派生：`o>0` → **IN_USE**；否则看剩余 |
| 禁止 | "confirmed>0 → ACTIVE"（015 的错） | 有 occupied 时标 RELEASED |

### 3.3 四组案例

| 案例 | 类型 | 对账前 | RECONCILE | 对账后 | 状态 | 守恒 |
|---|---|---|---|---|---|---|
| A | 消耗型全确认 | u=3,c=2,r=0 | uq=3, cq=3 | c=5,u=0,avail=75 | EXHAUSTED | 75+0+5+0=80 ✓ |
| B | 消耗型部分 | u=3,c=2,r=0 | uq=3, cq=2 | c=4,u=0,avail=76 | EXHAUSTED | 76+0+4+0=80 ✓ |
| C | 占用型仍占用 | u=3,o=0,r=2 | uq=3, cq=2 | o=2,u=0,avail=76 | **IN_USE** | 76+2+0+2+0=80 ✓ |
| D | 占用型全结束 | u=3,o=0,r=2 | uq=3, cq=0 | o=0,u=0,avail=78 | PARTIALLY_USED（r=2） | 78+2+0=80 ✓ |

案例 D 若再 `RELEASE(2, from=reserved)` → `RELEASED`，avail=80。

### 3.4 并发与重复

1. 同一 `unknown_batch_id` **只能成功对账一次**（C10）；
2. 对账重试（同 op + 同指纹）→ 返回首次，不重复加 `consumed`/`occupied`；
3. 单线程顺序化：RECONCILE 只作用于 `unknown` 桶，与新 CONSUME/RELEASE 不交叉；
4. 同一批次不得被两次 RECONCILE 消费（不同 op 也不行）；
5. 证据不足 → **保持 UNKNOWN**，不乐观释放。

---

## 4. P0-3：指纹完整定义

### 4.1 字段集（按类型，顺序固定）

| 事件 | 字段 |
|---|---|
| RESERVE | `aid, resource, pool, qty` |
| CONSUME | `aid, resource, pool, reservation_id, qty` |
| RELEASE | `aid, resource, pool, reservation_id, from_bucket, qty` |
| TRANSFER | `aid, target, resource, reservation_id, target_reservation_id, qty` |
| MARK_UNKNOWN | `aid, resource, reservation_id, source_bucket, qty, unknown_batch_id` |
| RECONCILE | `aid, resource, reservation_id, unknown_batch_id, unknown_qty, confirmed_qty` |

不进入指纹：`event_id`、`gen`、`at_us`、`reason`（上下文/审计字段）。

### 4.2 编码（长度前缀）

```
fp_input = "v1"
for (name, value) in ordered_fields:
    v = encode(value);  fp_input += f"|{name}={len(v.encode('utf-8'))}:{v}"
fingerprint = sha256(fp_input).hexdigest()
```

规则：固定顺序、空值为长度 0（与"字段缺失"可区分）、UTF-8 原样、整数无前导零、枚举小写、布尔 `0/1`、**未知字段拒绝**、版本变更走 `v2` 且不与 `v1` 比较。

**为什么用长度前缀**：纯拼接会让 `a=1|b=23` 与 `a=12|b=3` 相撞；长度前缀使边界可判定。

### 4.3 八组幂等测试

| # | 序列 | 期望 |
|---|---|---|
| I1 | `RESERVE(O1,5)` ×2 | 一次生效，同 `reservation_id` |
| I2 | `CONSUME(O2,2)` ×2 | `consumed=2` |
| I3 | `CONSUME(O2,2)`→`(O2,3)` | `ID_CONFLICT` |
| I4 | `CONSUME(O2,aid=motion)`→`(O2,aid=task)` | `ID_CONFLICT` |
| I5 | `RESERVE(O3,pool=normal)`→`(O3,pool=safety)` | `ID_CONFLICT` |
| I6 | `TRANSFER(T1,target=perception)`→`(T1,target=task)` | `ID_CONFLICT` |
| I7 | `RECONCILE(R1,cq=2)`→`(R1,cq=1)` | `ID_CONFLICT` |
| I8 | 不同 op、同一 `unknown_batch_id` 各对账一次 | 第二次拒绝（批次已对账） |

---

## 5. P0-4：UNKNOWN 唯一出口

| 尝试 | 结果 | 理由 |
|---|---|---|
| `RELEASE(from=unknown)` | **拒绝** | 未知可能仍被占用，直接释放可能超卖 |
| 时间推进自动回流 | **禁止** | 时间不是证据 |
| `RECONCILE(confirmed=0)` | 允许，全部退回 | 有"未发生"的证据 |
| 证据不足 | 保持 UNKNOWN | 保守 |

**C13 相应修订**：UNKNOWN 只能经 RECONCILE 退出；不允许普通 RELEASE；不自动回流；对账失败保持 UNKNOWN。

若未来开放人工释放，必须先定义：授权主体、所需证据、如何证明执行已停、是否新增事件类型、如何防超卖。**未定义前不开放。**

---

## 6. P0-5：TRANSFER 第一阶段限制

| 项 | 裁决 |
|---|---|
| 消耗型 `reserved → reserved` | **允许**（唯一形态） |
| 占用型任意转移 | `NOT_IMPLEMENTED_PHASE1` |
| 消耗型从 `consumed` 转移 | 非法 |
| 部分转移 | 不支持（一条事件一个 `qty`） |

原子性：一条事件双效应；同 class；目标容量提交前检查；失败两侧不变；重试返回首次 `target_reservation_id`。

数值案例：源 `reserved=5`，TRANSFER 3 → 源 2 / 目标 3 / 池 `available` 75 不变 / `reserved` 5 不变 / `Σheld` 5 不变。

---

## 7. P0-6：REJECTED 与重建

| 问题 | 015 做法 | 016 做法 |
|---|---|---|
| REJECTED 影响数量 | 否 | 否（不变） |
| REJECTED 是否在日志 | 是 | 是（不可变） |
| REJECTED 是否进幂等索引 | **未定义** | **必须进** |
| 重建后重试 | 可能重放（索引丢失） | 返回首次拒绝结果 |
| `ID_CONFLICT` 记录 | 只说"记一条" | 记为 `REJECTED(reason=id_conflict, of_op=原op)`，**不改原结果** |

**重建伪代码**：REJECTED → 只写索引、跳过数量派生；其余事件 → 查索引，同指纹跳过，异指纹记 `replay_conflict`。

操作序列：`CONSUME(O9,2)` 生效 → 重试幂等 → `CONSUME(O9,3)` 得 `ID_CONFLICT` → 重建后索引仍记 `O9=(fp(qty=2), APPLIED)` → 条件变化后重试 `O9,qty=2` 仍返回首次结果。

---

## 8. C1–C13 复核（每条含正/负案例）

| 编号 | 条件 | 正常案例 | 负控制 | 结果 |
|---|---|---|---|---|
| C1a | 消耗型 `r+c+u ≤ cap` | 示例 A `0+3+0=3≤80` | consumed 记 81 | PASS / FAIL |
| C1b | 占用型 `r+o+u ≤ cap` | 示例 B `2+1+0=3≤80` | occupied 79 且 r=5 | PASS / FAIL |
| C2 | `available ≥ 0` | 示例 A `77` | 超额 → -1 | PASS / FAIL |
| C3a | 消耗型全局等式 | `77+0+3+0=80` | 删一条 RELEASE | PASS / FAIL |
| C3b | 占用型全局等式 | `77+2+0+1+0=80` | 只减 occupied | PASS / FAIL |
| **C3c** | 逐预留 `qty=r+o+c+u+rel` | 示例 B `5=2+1+0+0+2` | 015 的错公式 | PASS / FAIL |
| C4 | held 可溯源 | 正常链路 | 无 RESERVE 的 CONSUME | PASS / FAIL |
| C5 | gen 不倒退 | 同代际 | 旧 gen 消费 | PASS / FAIL |
| C6 | 同 op 不重复生效、不跨 kind | I1 | 同 op 先 RESERVE 后 CONSUME | PASS / FAIL |
| C7 | `event_id` 唯一 | 正常 | 复制事件 | PASS / FAIL |
| C8 | 状态派生合法 | 示例 E `IN_USE` | occupied>0 标 RELEASED | PASS / FAIL |
| C9 | TRANSFER 守恒、同 class | 示例 G | 只加不减 | PASS / FAIL |
| C10 | 批次只对账一次 | 示例 C | I8 | PASS / FAIL |
| C11 | 指纹一致 / `ID_CONFLICT` | I3 | 异指纹当幂等 | PASS / FAIL |
| C12 | RELEASE 来源合法 | 示例 A | `from=unknown` | PASS / FAIL |
| C13 | UNKNOWN 只经 RECONCILE | 示例 C/D | 时间推进自减 | PASS / FAIL |

**新增字段需求**：C4 需要 `origin_request_id`；C8 需要五桶；C10 需要 `unknown_batch_id`。这些字段在 016 的 `Event` / reservation 结构里已列入。

---

## 9. 第一阶段范围（统一声明）

| 项 | 内容 |
|---|---|
| 实现资源 | `cpu`、`bus`（消耗型） |
| 占用型 `ram`/`slot` | 仅设计，`NOT_IMPLEMENTED_PHASE1` |
| TRANSFER | 仅 `consumable reserved → reserved` |
| UNKNOWN 出口 | 仅 `RECONCILE` |
| 持久化 / 崩溃恢复 | 无 |
| 占用型检查器（C1b/C3b/occupied 分支） | **设计验证，不得声称代码已通过** |

---

## 10. 尚未解决

| # | 事项 |
|---|---|
| D20 | `UNKNOWN_TTL`（仅告警） |
| D21 | `REJECTED` 是否计入 `records`/`trace_hash`（016 建议计入） |
| D22 | C 编号是否并入 R 编号体系 |
| D34 | 消耗型未用预留到期：作废 or 退回 |
| D35 | 占用型终止占用是否需独立确认（随占用型延后） |
| **D36** | 指纹严格模式与字段版本化（建议：加字段即 `v2`） |
| D1/D2/D6/D9/D17–D19 | **仍未触碰**，卡住实施的仍是 D1 与 D2 |

---

## 11. 本轮没有做的事

| 未做 | 证据 |
|---|---|
| 未改源代码 | `hara_sim/**` 零改动 |
| 未改测试 / 场景 / `features.json` / 依赖 | 全部未动 |
| 未实施 Ledger / Fencing | 全为设计 |
| 未引入持久化 / 数据库 / 共识 | 无 |
| 未顺手解决 D1/D2/D6/D9/D17–D19 | 原样 |

---

## 12. 验收自查

| 验收点 | 结果 |
|---|---|
| 各分桶可手算 | ✅ 示例 A/B 逐步表 |
| 消耗型与占用型生命周期一致 | ✅ 同一套事件，派生分叉；状态由桶派生 |
| RECONCILE 正确恢复状态 | ✅ 四案例 + 按类别 |
| 指纹覆盖关键业务参数 | ✅ 六类字段集 + 长度前缀编码 |
| UNKNOWN 出口唯一且安全 | ✅ 仅 RECONCILE |
| TRANSFER 限于第一阶段可验范围 | ✅ 仅消耗型 reserved→reserved |
| REJECTED 重建后仍幂等 | ✅ 进索引、跳过数量 |
| C1–C13 与协议一致 | ✅ 逐条正/负案例 |
