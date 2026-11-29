# HARA 协议修订记录 018

> 日期：2026-11-29
> 范围：C4 溯源模型（TRANSFER 目标创建的矛盾）、`gen` 与 `operation_id` 的幂等语义
> 性质：**设计修订，未实施任何代码**。前置包：`docs/packages/017-20261129.md`

---

## 0. 一句话

017 的 C4 要求"每个预留都有 RESERVE 事件"，但 TRANSFER 直接创建目标预留——**三者不可能同时成立**。018 让 C4 接受**两种合法创建来源**（RESERVE / TRANSFER 目标侧），并把 `gen` 明确为**上下文**而非业务意图，配套把拒绝分成两类，避免代际更新后操作被永久锁死。

---

## 1. P0：C4 与 TRANSFER 目标创建的冲突

### 1.1 0217 的三条原文（矛盾就在这里）

| 位置 | 原文 |
|---|---|
| §4.1 | TRANSFER 目标预留由 TRANSFER 创建，`origin_request_id` = TRANSFER 的 `operation_id` |
| §5.4 | TRANSFER 直接创建目标预留，**没有独立 RESERVE 事件** |
| §4.2 C4 第一步 | 每个预留必须存在一条 RESERVE，且 `origin_request_id` 等于该 RESERVE 的 `operation_id` |

按第三条，TRANSFER 创建的目标预留**必然 FAIL**——它没有 RESERVE。

### 1.2 为什么不能"补一条 RESERVE"

补 RESERVE 会让目标预留凭空多一次 `reserved += q`，而源侧的 `reserved` 并没有相应减少（TRANSFER 在池级是"左口袋到右口袋"）。结果：池级 `reserved` 翻倍、守恒破。

**结论：不得为满足检查器而伪造改变数量的创建事件。** 修检查器，不改账本事实。

### 1.3 018 定稿：两种合法创建来源

| 创建来源 | 创建记录 | 识别字段 | `origin_request_id` |
|---|---|---|---|
| 普通 RESERVE | `kind=RESERVE` 事件 | `reservation_id` | = 该 RESERVE 的 `operation_id` |
| TRANSFER 目标侧 | `kind=TRANSFER` 事件（同一条承载四个效应） | `target_reservation_id` | = 该 TRANSFER 的 `operation_id` |

**重建时的创建记录查找（唯一识别）**：

```
creation_record(res) :=
    RESERVE  where reservation_id == res        （若唯一存在）
  | TRANSFER where target_reservation_id == res （若唯一存在）
  | None                                        → C4 FAIL
两种同时存在 → 重复创建 → C4 FAIL
```

### 1.4 一条 TRANSFER 事件必须同时记录的五件事

```
① 源 reserved_remaining −= q
② 源 transferred_out_total += q
③ 目标预留创建（target_reservation_id）
④ 目标 origin_request_id = 本 TRANSFER 的 operation_id
⑤ 目标 parent_reservation_id = 源 reservation_id
```

这五件事在同一 `event_id` 下，重建时不可能只发生一半（C3c + C9 双保险）。

### 1.5 C4 重写为五步

| 步 | 内容 |
|---|---|
| ① 创建唯一 | `creation_record(res)` 存在且不重复 |
| ② 类型匹配 | RESERVE → origin == 该 op；TRANSFER → `target_reservation_id == res` ∧ origin == 该 op ∧ `parent_reservation_id == 源` |
| ③ 后续继承 | 该 res 的每条 CONSUME/RELEASE/MARK_UNKNOWN/RECONCILE 的 origin == res.origin |
| ④ 转移链有效 | 父预留存在；`record.qty ≤` 父的累计可转出量 |
| ⑤ 父可已终结 | 父处于 RELEASED/EXHAUSTED/CLOSED_MIXED **不影响** ④ —— 来源链是历史事实 |

---

## 2. P0 的四组案例（含预期状态与 C4 判定）

基准：`P_n=80`；源预留 `S`（`qty=5, r=5`）。

### 案例 1：普通 RESERVE 正常创建 → **PASS**

| 步 | 事件 | 状态 |
|---|---|---|
| 1 | `RESERVE(O1, qty=5)` | S: `r=5`，origin=O1，创建记录=RESERVE(O1) |
| 2 | `CONSUME(O2, 2)` | S: `r=3, c=2`，origin 继承 O1 |

C4：① RESERVE 唯一 ② origin==O1 ③ CONSUME.origin==O1 ④ 无转移 ⑤ 不适用 → **PASS**
数量：`5 = 3+0+2+0+0+0` ✓；池 `75+5=80` ✓

### 案例 2：TRANSFER 正常创建目标 → **PASS**

| 步 | 事件 | 状态 |
|---|---|---|
| 1 | `RESERVE(O1,5)` | S: r=5 |
| 2 | `TRANSFER(T1, src=S, target=perception, qty=3)` | S: `r=2, tout=3`；T: 新建 `qty=3, r=3`，origin=T1，parent=S |

C4：S 走 RESERVE 分支 PASS；T 的创建记录 = TRANSFER(T1) ② `target_reservation_id==T` ∧ origin==T1 ∧ parent==S ④ 父 S 存在且 `tout=3 ≥ 3` → **PASS**
数量：S `5=2+0+0+0+0+3` ✓；T `3=3+…` ✓；池 `reserved` 仍 5 ✓

### 案例 3：目标缺少 `parent_reservation_id` → **FAIL**

```
TRANSFER(T9, src=S, target=task, qty=2) 但目标预留的 parent_reservation_id = None
```

C4：② 要求 `parent_reservation_id == 源` → **FAIL**
数量本身仍守恒（`S: r=3, tout=2`；`T: qty=2`）——**说明 C4 抓的是溯源，不是数量**；这正是需要两条独立检查器的原因。

### 案例 4：目标无合法创建事件 / 转出量不足 → **FAIL**

| 变体 | 构造 | C4 判定 |
|---|---|---|
| 4a 无创建记录 | 手工塞一个不存在的 `reservation_id` 的 CONSUME | ① 找不到 `creation_record` → **FAIL** |
| 4b 转出量不足 | S 当前 `r=3`（`tout=2`，总额 5），却出现 `TRANSFER(qty=4)` 的目标预留 | ④ `qty=4 >` 父可转出量 → **FAIL** |
| 4c 重复创建 | 同一 `res` 既有 RESERVE 又有 TRANSFER 声明 | ① 两条创建声明 → **FAIL** |

### 案例对照表

| # | 构造 | 数量是否守恒 | C4 |
|---|---|---|---|
| 1 | 普通 RESERVE | ✓ | **PASS** |
| 2 | TRANSFER 建目标 | ✓ | **PASS** |
| 3 | 缺 parent | ✓ | **FAIL** |
| 4a | 无创建记录 | — | **FAIL** |
| 4b | 转出量不足 | ✗（会破 C3c） | **FAIL** |
| 4c | 重复创建 | ✗（会破池级） | **FAIL** |

**这条对照表说明**：数量检查（C3c/C9）和溯源检查（C4）互不替代——案例 3 数量对、溯源错。

---

## 3. P1：`gen` 与 `operation_id` 的幂等语义

### 3.1 先定语义

| 概念 | 语义 | 是否属于"业务意图" |
|---|---|---|
| `operation_id` | 一次业务状态变更的意图 | ✅ 是 |
| `gen` | 该操作当时的授权上下文 | ❌ 否 |

**结论：`gen` 不进指纹**（与 `at_us`、`event_id` 同类）。

### 3.2 为什么不能简单"进了指纹"或"完全不进"

| 方案 | 后果 |
|---|---|
| `gen` 进指纹 | 代际更新后同意图重试 → 指纹不同 → `ID_CONFLICT`。可它根本不是冲突，只是换了授权上下文 |
| `gen` 不进指纹 + 拒绝一律入索引 | 因 `stale_gen` 被拒的意图，重试永远返回旧拒绝 → **永久锁死** |

### 3.3 018 定稿：拒绝分两类

| 类别 | 拒绝原因 | 进 `result_index` | 重试行为 |
|---|---|---|---|
| **业务拒绝** | `insufficient` / `invalid_qty` / `pool_denied` / `over_consume` / `over_release` / `illegal_source` / `no_unknown_to_reconcile` / `id_conflict` | ✅ | 返回**同一拒绝** |
| **上下文拒绝** | `stale_gen` / `gen_expired` / `rate_limited` / `coordinator_unavailable` | ❌ | 换新 gen 后**正常执行** |

**判据**：这次拒绝是否对"意图本身"做了裁决。`insufficient` 是（意图不成立）；`stale_gen` 否（上下文不成立，意图没被看）。

### 3.4 四条规则

1. `gen ∉ fingerprint`；
2. 同 op + 同指纹 + 同 gen：按类别处理；
3. 同 op + 同指纹 + **不同 gen**：同一意图的再次尝试——此前为上下文拒绝 → 正常执行；此前已 APPLIED → 返回首次成功（不重复生效）；
4. 业务条件变了（数量/资源/桶/目标）→ **必须换新 op**，否则 `ID_CONFLICT`。

**同一 `operation_id` 允许跨代际使用的前提**：它从未产生**业务结果**（既无 APPLIED，也无业务拒绝）。

### 3.5 五组正反案例

| # | 序列 | 期望 | 类别 |
|---|---|---|---|
| G1 | `CONSUME(O1,2)`@gen5 → 业务拒绝 `insufficient` → 同 op @gen6 | 返回**同一** `insufficient` | 业务（固化） |
| G2 | `CONSUME(O2,2)`@gen4 → 上下文拒绝 `stale_gen` → @gen5 | **正常执行** | 上下文（可重试） |
| G3 | `CONSUME(O3,2)`@gen5 APPLIED → @gen6 同 op | 返回首次结果，**不重复扣减** | 幂等优先 |
| G4 | `CONSUME(O4,2)`@gen5 → 同 op `qty=3`@gen6 | `ID_CONFLICT` | 参数变 → 新意图 |
| G5 | `RESERVE(O5,5)`@gen5 上下文拒绝 → 另发 `O6`@gen5 | 两者独立，互不去重 | 换 op 即换意图 |

### 3.6 与 C5 的关系（不要混淆）

| 检查器 | 管什么 |
|---|---|
| **C5** | `CONSUME.gen ≥ RESERVE.gen` —— **账本内**的代际单调性（防旧代际动新预留） |
| **C6** | 同 op 不得两条生效、不得跨 kind |
| **C11** | 同 op 指纹一致；异指纹 → `ID_CONFLICT` |

`gen` 不进指纹 ≠ 放弃代际约束：它在事件里仍被记录，由 C5 强制。

---

## 4. 影响面

| 文档 | 改动 |
|---|---|
| `HARA-RESOURCE-LEDGER-SPEC.md` §4.1 | 新增"两种创建来源"表 + 五效应清单 + `creation_record` 定义 |
| §4.2 | C4 从四步重写为五步；声明"父可已终结" |
| §7.5 | 新增 gen 语义小节（含两类拒绝、四条规则、五组案例） |
| §7.6 | 幂等测试标题恢复（I1–I9） |
| §9 | C4 行改为两种创建来源 + 新负控制 |
| §11 | 新增 D38 |
| `HARA-MINIMUM-SIMULATION-MODEL.md` | 无结构改动（C4 引用自动跟随 §9） |
| `HARA-DESIGN-CONFLICTS.md` | 新增 D38 状态说明 |

---

## 5. 仍未解决

| # | 事项 |
|---|---|
| D20 | `UNKNOWN_TTL`（仅告警） |
| D21 | `REJECTED` 是否计入 `records`/`trace_hash`（建议计入；上下文拒绝是否计入需复议） |
| D22 | C 编号是否并入 R 编号 |
| D34 | 消耗型未用预留到期：作废 or 退回 |
| D35 | 占用型终止占用确认（随占用型延后） |
| D36 | 指纹字段版本化（建议加字段即 `v2`） |
| D37 | `CLOSED_MIXED` 是否需拆明细事件 |
| **D38** | 拒绝分类表是否完备（新拒绝原因归业务还是上下文） |
| D1/D2/D6/D9/D17–D19 | **仍未触碰**；卡住实施的是 D1 与 D2 |

---

## 6. 本轮没有做的事

| 未做 | 证据 |
|---|---|
| 未改源代码 | `hara_sim/**` 零改动 |
| 未改测试 / 场景 / `features.json` / 依赖 | 全部未动 |
| 未实现 Ledger | 全为设计 |
| 未触碰 Safety / Arbiter / Executor | 无 |
| 未处理 D1/D2/D6/D9/D17–D19 | 原样 |

---

## 7. 验收自查

| 验收点 | 结果 |
|---|---|
| 两种创建来源是否区分 | ✅ RESERVE / TRANSFER 目标侧 |
| C4 是否接受两者且不降要求 | ✅ 五步；缺 parent / 重复创建 / 转出不足均 FAIL |
| 是否伪造 RESERVE | ❌ 明确禁止，并给出会破守恒的理由 |
| 单条 TRANSFER 是否记录五件事 | ✅ ①–⑤ 清单 |
| 目标创建是否可在重建时唯一识别 | ✅ `creation_record(res)` 查找规则 |
| 父预留终结是否影响链 | ✅ 不影响（⑤） |
| 四组案例 + 预期与判定 | ✅ 案例 1–4 + 对照表 |
| `gen` 是否进指纹 | ❌ 不进（上下文） |
| 代际更新后重试是否被锁死 | ❌ 不会（上下文拒绝不入索引） |
| 跨代际复用前提 | ✅ 从未产生业务结果 |
| 正反案例 | ✅ G1–G5 |
