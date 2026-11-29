# HARA 协议修订记录 017

> 日期：2026-11-29
> 范围：TRANSFER 与逐预留恒等冲突、REJECTED 重建覆盖、指纹含自动生成 ID、C4 字段缺失
> 性质：**设计修订，未实施任何代码**。前置包：`docs/packages/016-20261129.md`

---

## 0. 一句话

016 的三处矛盾都源于"用一个结构表达两件事"：转出塞进"归还"、冲突记录塞进"首次结果索引"、自动生成的 ID 塞进"调用方指纹"。017 各拆一份：**第六桶、第三个索引、字段来源标注**。

---

## 1. 四个 P0 的原文与修法

| # | 016 的问题原文 | 017 修法 | 位置 |
|---|---|---|---|
| P0-1 | `TRANSFER`：源 `reserved_remaining -= qty`，`released_total` 不变，目标新建 qty | 新增第六桶 **`transferred_out_total`**；恒等式、状态派生、C3c、C9、算例同步 | Ledger §3、§5.4、§6.3、§9 |
| P0-2 | `rebuild` 把 REJECTED 写入同一 `operation_id` 索引 → `ID_CONFLICT` 覆盖原 APPLIED | 拆 **三索引**：`result_index`（首次结果，永不覆盖）/ `conflict_log` / `anomalies` | Ledger §8 |
| P0-3 | 指纹含 `unknown_batch_id`（Ledger 生成）、`target_reservation_id`（生成主体不明） | 逐字段标注 **CALLER_INPUT / LEDGER_GENERATED**；指纹只含前者；明确自动 ID 的幂等返回时序 | Ledger §7 |
| P0-4 | C4 要求 `origin_request_id`，Event 里没有 | Event 增 `origin_request_id` + `parent_reservation_id`；定义生成/继承规则与 C4 检查 | Ledger §4 |

---

## 2. P0-1 证明：为什么必须加第六桶

### 2.1 016 的算式自相矛盾

```
源预留 qty=5，转出 3
016：reserved_remaining 5→2；released_total 不变；目标新建 3
恒等式（016 五桶）：qty = r + o + c + u + rel
代入：5 = 2 + 0 + 0 + 0 + 0 = 2     ← 破
```

### 2.2 为什么不能塞进 `released_total`

| 桶 | 语义 | 资源实际去往 |
|---|---|---|
| `released_total` | 已**归还池** | 回到 `available` |
| 转出 | 资源**仍在池内**，换 owner | 变成目标预留的 `reserved_remaining` |

把转出记成"归还"，会让 `available` 凭空多一份（实际没多），且无法回答"这笔额度是还回来了还是给出去了"。

### 2.3 为什么两个审计桶都不进全局守恒

| 桶 | 已在哪计过一次 |
|---|---|
| `released_total` | 已在 `available` 里 |
| `transferred_out_total` | 已在目标预留的 `reserved_remaining` 里 |

再计入池级等式就是**重复计入**。

### 2.4 三层算例（源 / 目标 / 池）

**转移前**：源 `qty=5, r=5` → `5=5` ✓；池 `avail=75, reserved=5` → `80` ✓

**转移后**：

| 层 | 值 | 恒等/守恒 |
|---|---|---|
| 源 | `r=2, tout=3` | `5 = 2+0+0+0+0+3` ✓ |
| 目标 | `qty=3, r=3`，`parent=源id` | `3 = 3+…` ✓ |
| 池 | `avail=75`（不变）、`reserved=5`（2+3，不变） | `75+5=80` ✓ |

**再释放 2 后**（混合终态）：源 `0/0/0/0/2/3` → `5=0+0+0+0+2+3` ✓；状态 **`CLOSED_MIXED`**；池 `avail=77, reserved=3` → `80` ✓

### 2.5 状态派生同步（新增两个）

| 状态 | 条件 |
|---|---|
| `TRANSFERRED` | `r=0 ∧ o=0 ∧ u=0 ∧ c=0 ∧ tout>0 ∧ rel=0` |
| `CLOSED_MIXED` | `r=0 ∧ o=0 ∧ u=0 ∧ c=0 ∧ tout>0 ∧ rel>0` |

**为什么加 `CLOSED_MIXED`**：既转出又归还，归到任一单方都是隐瞒事实。

---

## 3. P0-2：三索引重建

### 3.1 三类记录的去向

| 记录 | 进 `result_index`？ | 进 `conflict_log`？ | 改数量？ |
|---|---|---|---|
| 普通 REJECTED（首次被拒） | ✅ 作为**首次结果** `REJECTED:<reason>` | — | 否 |
| `ID_CONFLICT` 产生的 REJECTED | ❌ **不进** | ✅ | 否 |
| 重建期发现的重复/矛盾 | ❌ | ❌ | 否（记 `anomalies`） |

**核心规则**：`result_index` 用 `setdefault`（先到先得），**任何后到记录都无法覆盖首次结果**。

### 3.2 rebuild 伪代码

```python
for e in sorted(events, key=(at_us, event_id)):
    if e.kind == "REJECTED":
        if e.reason == "id_conflict":
            conflict_log.append(e)                     # 不动索引
        else:
            result_index.setdefault(e.operation_id,
                                    (e.fingerprint, "REJECTED:" + e.reason))
        continue
    prev = result_index.get(e.operation_id)
    if prev is None:
        apply(e, state); result_index[e.operation_id] = (e.fingerprint, "APPLIED:"+e.event_id)
    else:
        anomalies.append(("duplicate_replay" if prev[0]==e.fingerprint else "replay_conflict", e.event_id))
```

### 3.3 四组重建测试

| # | 序列 | `result_index` | `conflict_log` | 数量 |
|---|---|---|---|---|
| R1 | `CONSUME(O5,2)` 生效 → `(O5,3)` 得 ID_CONFLICT | `O5=APPLIED`（**未被覆盖**） | 1 条 | 只算一次 |
| R2 | `RESERVE(O6,5)` 被拒 → 重建 | `O6=REJECTED:insufficient` | 0 | 无 |
| R3 | 同 op 同指纹重试 | 首次不变 | 0 | 只算一次 |
| R4 | 同 op 异指纹重试 | 首次不变 | 0（走 anomalies） | 只算一次 |

**R2 是 016 的真 bug**：跳过 REJECTED 会让"曾被拒"的请求在容量变宽后被重新执行，同一意图出现两种结果。

---

## 4. P0-3：指纹只含调用方输入

### 4.1 字段来源标注

| 事件 | 指纹字段 | 说明 |
|---|---|---|
| RESERVE | `kind, aid, resource, pool, qty` | 全 CALLER_INPUT |
| CONSUME | `kind, aid, resource, pool, reservation_id, qty` | `reservation_id` 由调用方从首次响应取 |
| RELEASE | `kind, aid, resource, pool, reservation_id, from_bucket, qty` | 同上 |
| TRANSFER | `kind, aid, target, resource, reservation_id, qty` | **无 `target_reservation_id`**（Ledger 生成） |
| MARK_UNKNOWN | `kind, aid, resource, reservation_id, source_bucket, qty` | **无 `unknown_batch_id`**（Ledger 生成） |
| RECONCILE | `kind, aid, resource, reservation_id, unknown_batch_id, unknown_qty, confirmed_qty` | 此处的 `unknown_batch_id` **由调用方传入** |

**同一个 `unknown_batch_id` 在两类事件里来源不同**——这是 016 混乱的根源，017 明确写开。

### 4.2 自动生成 ID 的幂等返回

| 事件 | Ledger 生成 | 首次响应 | 重试 |
|---|---|---|---|
| RESERVE | `reservation_id` | 返回 R1 | 返回**同一个** R1 |
| TRANSFER | `target_reservation_id` | 返回 R2 | **不新建**，返回 R2 |
| MARK_UNKNOWN | `unknown_batch_id` | 返回 U1 | **不重复标记**，返回 U1 |

**MARK_UNKNOWN 时序**：

```
首次 CALLER → op=M1, res, bucket=reserved, qty=3
     LEDGER  → 标记 3；生成 U1；返回 {unknown_batch_id:"U1"}
重试 CALLER → op=M1, 同参数（指纹不含 U1）
     LEDGER  → 命中索引 → 返回 {unknown_batch_id:"U1"}
```

**TRANSFER 时序**：

```
首次 CALLER → op=T1, src=res1, target=perception, qty=3
     LEDGER  → 源 tout+=3；新建 res2；返回 {target_reservation_id:"res2"}
重试 CALLER → op=T1, 同参数（指纹不含 res2）
     LEDGER  → 命中索引 → 返回 {target_reservation_id:"res2"}，不新建
```

---

## 5. P0-4：`origin_request_id` 补齐

| 事件 | `origin_request_id` | `parent_reservation_id` |
|---|---|---|
| RESERVE | = 自己的 `operation_id`（自生根） | `None` |
| CONSUME / RELEASE / MARK_UNKNOWN / RECONCILE | 继承其预留的 origin | 继承 |
| TRANSFER（源侧） | 源的 origin | `None` |
| TRANSFER（目标预留） | = TRANSFER 的 `operation_id`（**新根**） | **= 源 `reservation_id`** |

**C4 检查（四步）**：

1. 每份 held 单位的预留存在一条 RESERVE，且 `origin_request_id` 等于该 RESERVE 的 `operation_id`；
2. 该预留后续事件 origin 与 RESERVE 一致；
3. TRANSFER 创建的目标预留必须有 `parent_reservation_id`，且父预留存在；
4. 父预留若已被 `transferred_out_total` 覆盖，计为合法链（不要求父仍存活）。

**负控制**：手工写一条 `CONSUME` 指向不存在的 RESERVE → C4 红。

---

## 6. P1 两项

### 6.1 P1-1：检查器编号统一

| 位置 | 原文 | 现在 |
|---|---|---|
| 模型 §6「能验证」表 | "C1–C6 检查器" | **C1a–C13（统一引用 Ledger SPEC §9）** |
| 模型 §6.7 | "五桶恒等 `qty = r+o+c+u+rel`" | **六桶 `qty = r+o+c+u+rel+tout`** |

**复核结果（实测，不是"应该"）**：`Select-String -Pattern 'C1–C6'` 在 `docs/specs/` 下命中 **4 处**，全部是**历史对照引用**：

| 文件 | 位置 | 性质 |
|---|---|---|
| `protocol-revision-014.md` | L231 | 014 的"修订前 → 修订后"对照表，原文引用 |
| `protocol-revision-017.md` | L192 | 本文件的映射表，引用旧表述 |
| `protocol-revision-017.md` | L195/L274 | 本文件对"是否清零"的说明 |

**结论**：**实现相关文档（账本规格、最小仿真模型）已无旧引用**；历史修订记录保留原文作对照是必要的，不删。不得把"历史记录里出现旧编号"读成"实施文档还在用旧范围"。

### 6.2 P1-2：kind 进指纹域

- `kind` 作为**第一个**指纹字段；
- 同 op 跨 kind → 指纹必然不同 → `ID_CONFLICT`（不是幂等返回）；
- 同 op 同 kind 同参数 → 指纹稳定，重试幂等。

**跨 kind 测试（I8）**：`RESERVE(O9,5)` → `CONSUME(O9,5)` → `ID_CONFLICT`。

---

## 7. C1–C13 变更摘要

| 编号 | 017 变化 |
|---|---|
| C3c | 五桶 → **六桶**（含 `tout`） |
| C4 | 明确四步检查 + 需要 `origin_request_id`/`parent_reservation_id` |
| C9 | 明确源侧 `tout += q`、池 `reserved` 不变 |
| 其他 | 不变（C1a/C1b/C2/C3a/C3b/C5/C6/C7/C8/C10/C11/C12/C13） |

**C9 与 C3c 的分工**：016 的转出 bug 在池级看不出来（`reserved` 总量没变），只有 C3c 能抓到。这是"检查器要查对层级"的例证。

---

## 8. 新增/修订的设计级测试清单

| 组 | 编号 | 内容 |
|---|---|---|
| 幂等 | I1–I9 | 含新增 I9（MARK_UNKNOWN 重试返回同批次 ID）、I8（跨 kind 冲突） |
| 重建 | R1–R4 | 见 §3.3 |
| 转移 | T1–T3 | T1 正常三层守恒；T2 重试不新建；T3 源不足只拒不改账 |
| 生命周期 | L1–L3 | L1 消耗型全周期；L2 占用型全周期；L3 混合终态 `CLOSED_MIXED` |
| 对账 | C1–C4（案例组） | 消耗型全/部分确认；占用型仍占用/全结束 |
| 溯源 | O1–O2 | O1 origin 链完整；O2 负控制（断链） |

---

## 9. 仍未解决

| # | 事项 |
|---|---|
| D20 | `UNKNOWN_TTL`（仅告警） |
| D21 | `REJECTED` 是否计入 `records`/`trace_hash`（建议计入） |
| D22 | C 编号是否并入 R 编号 |
| D34 | 消耗型未用预留到期：作废 or 退回 |
| D35 | 占用型终止占用确认（随占用型延后） |
| D36 | 指纹字段版本化（建议加字段即 `v2`） |
| **D37** | `CLOSED_MIXED` 是否需拆明细事件 |
| D1/D2/D6/D9/D17–D19 | **仍未触碰**；卡住实施的是 D1 与 D2 |

---

## 10. 本轮没有做的事

| 未做 | 证据 |
|---|---|
| 未改源代码 | `hara_sim/**` 零改动 |
| 未改测试 / 场景 / `features.json` / 依赖 | 全部未动 |
| 未实现 Ledger | 全为设计 |
| 未引入持久化 / 数据库 / 共识 | 无 |
| 未触碰 Safety / Arbiter / Executor | 无 |
| 未处理 D1/D2/D6/D9/D17–D19 | 原样 |

---

## 11. 验收自查

| 验收点 | 结果 |
|---|---|
| TRANSFER 与六桶恒等是否同时成立 | ✅ 源 `5=2+0+0+0+0+3` |
| 转出量归属是否明确 | ✅ `transferred_out_total` |
| 三层算例 | ✅ 源/目标/池各一组 |
| ID_CONFLICT 是否覆盖原结果 | ✅ 不进 `result_index` |
| 四组重建测试 | ✅ R1–R4 |
| 指纹是否只含调用方输入 | ✅ 逐字段标注 |
| 自动生成 ID 的幂等返回 | ✅ 三事件时序 |
| C4 字段是否齐全 | ✅ `origin_request_id` + `parent_reservation_id` |
| kind 是否进指纹域 | ✅ 首个字段 |
| 旧检查器引用是否清除 | ⚠️ **实现文档已清零**；历史修订记录保留 4 处原文对照（见 §6.1 实测表） |
