# HARA 协议修订记录 019

> 日期：2026-11-29
> 范围：上下文拒绝的重建逻辑、TRANSFER 双侧溯源字段、C5 对 TRANSFER 创建预留的适配、ID_CONFLICT 分类统一
> 性质：**设计修订，未实施任何代码**。前置包：`docs/packages/018-20261129.md`

---

## 0. 一句话

018 的三处遗留：**拒绝分类只写在散文里、没进 Event 也没进 rebuild**；**一个 `origin_request_id` 要同时装源和目标的根**；**C5 只认 RESERVE 的 gen**。019 各补一个结构：`rejection_class` 字段 + `context_log`、双来源字段、`created_gen`。

---

## 1. P0-1：上下文拒绝的重建矛盾

### 1.1 018 的原文（矛盾就在这里）

| 位置 | 原文 |
|---|---|
| §7.5.2 | 上下文拒绝（`stale_gen` 等）**不**进 `result_index` |
| §8.2 rebuild | `if e.reason == "id_conflict": conflict_log ... else: result_index.setdefault(...)` |

按 §8.2，除 `id_conflict` 外的所有 REJECTED（含 `stale_gen`）都会进 `result_index` → **代际过期被固化成永久拒绝**，之后即便 APPLIED 也进不去。这是 018 自己写反的地方。

### 1.2 修法：分类进 Event，rebuild 按类分派

`kind=REJECTED` 的事件**必须**带 `rejection_class`：

| 类 | reason | 进 `result_index` | 归入 | 能否被后续 APPLIED 覆盖 |
|---|---|---|---|---|
| `BUSINESS` | `insufficient` / `invalid_qty` / `pool_denied` / `over_consume` / `over_release` / `illegal_source` / `no_unknown_to_reconcile` | ✅ | `result_index` | ❌（业务结果固化） |
| `CONTEXT` | `stale_gen` / `gen_expired` / `rate_limited` / `coordinator_unavailable` | ❌ | `context_log` | ✅（索引为空，APPLIED 正常生效） |
| `ID_CONFLICT` | `id_conflict` | ❌ | `conflict_log` | ✅（不碰索引） |

**校验**：`rejection_class` 与 `reason` 必须匹配上表；不匹配 → `anomalies`，且不改索引。

### 1.3 四条日志

| 日志 | 内容 |
|---|---|
| `result_index[op]` | 首次**业务**结果（APPLIED 或 BUSINESS_REJECTED），永不覆盖 |
| `context_log[]` | 上下文拒绝审计（不参与幂等判定） |
| `conflict_log[]` | `ID_CONFLICT` 审计（不覆盖原结果） |
| `anomalies[]` | 重复/矛盾/非法分类 |

### 1.4 事件顺序保证

事件按 `(at_us, event_id)` 排序重建：

- 上下文拒绝在前、APPLIED 在后 → 索引此时为空 → **APPLIED 正常写入**；
- 人为构造"APPLIED 后又出现上下文拒绝" → 只进 `context_log`，**不覆盖** `result_index`。

### 1.5 六组必测场景（R5–R10）

| # | 序列 | `result_index` | 日志 | 数量 |
|---|---|---|---|---|
| R5 | `stale_gen` → 新 gen → APPLIED → rebuild | `APPLIED` | `context_log` 1 | 只算 APPLIED 一次 |
| R6 | `gen_expired` → 新 gen → APPLIED → rebuild | `APPLIED` | `context_log` 1 | 同上 |
| R7 | `insufficient` → 新 gen 重试 → rebuild | `BUSINESS_REJECTED:insufficient` | — | 无 |
| R8 | APPLIED → 新 gen 重试 → rebuild | 首次 `APPLIED` | `anomalies: duplicate_replay` | 只算一次 |
| R9 | APPLIED → 异指纹 → `ID_CONFLICT` → rebuild | 首次 `APPLIED`（未覆盖） | `conflict_log` 1 | 只算一次 |
| R10 | APPLIED → 后到 CONTEXT 拒绝 → rebuild | 首次 `APPLIED`（不被覆盖） | `context_log` 1 | 不受影响 |

---

## 2. P0-2：TRANSFER 双侧溯源字段

### 2.1 018 的歧义

Event 只有一个 `origin_request_id`。TRANSFER 同时涉及：

- 源预留：继承源 origin（例 `O1`）
- 目标预留：origin = TRANSFER 的 op（例 `T1`）

**同一个字段在同一事件里要装两个不同的值**——不可能。

### 2.2 019 修法：拆成双字段 + 明确作用域

| 字段 | 作用域 | TRANSFER 上的值 | 其他事件 |
|---|---|---|---|
| `origin_request_id` | **本事件所属预留（源侧）** | 源预留的 origin（继承，如 `O1`） | 继承其预留 |
| `target_origin_request_id` | **仅 TRANSFER**：新建目标预留的根 | = 本 TRANSFER 的 `operation_id`（如 `T1`） | `None` |
| `parent_reservation_id` | **仅 TRANSFER**：目标的来源预留 | = 源 `reservation_id`（如 `S`） | `None` |

**一个字段只装一个值**，两个来源各用一个字段。这是 019 的核心修法。

### 2.3 `creation_record` 与 C4 的字段读取（重写）

```
creation_record(res) :=
    RESERVE  where reservation_id == res          （唯一）
  | TRANSFER where target_reservation_id == res   （唯一）
  | None → FAIL
两条同时存在 → 重复创建 → FAIL
```

C4 五步的字段读取：

| 步 | 若创建记录是 RESERVE | 若创建记录是 TRANSFER |
|---|---|---|
| ① 唯一 | `reservation_id == res` 唯一 | `target_reservation_id == res` 唯一 |
| ② 匹配 | `res.origin_request_id == record.operation_id` | `res.origin_request_id == record.target_origin_request_id` ∧ `res.parent_reservation_id == record.reservation_id` |
| ③ 继承 | 后续事件 `origin_request_id == res.origin_request_id` | 同左 |
| ④ 转移链 | 不适用 | 父预留存在；`record.qty ≤` 父的可转出累计 |
| ⑤ 父可终结 | — | 父处于 RELEASED/EXHAUSTED/CLOSED_MIXED 不影响 ④ |

### 2.4 字段案例（源根 O1、转移根 T1）

| 事件 | `reservation_id` | `origin_request_id` | `target_origin_request_id` | `parent_reservation_id` |
|---|---|---|---|---|
| `RESERVE(O1, qty=5)` | S | **O1** | `None` | `None` |
| `CONSUME(O2, 2)` on S | S | **O1**（继承） | `None` | `None` |
| `TRANSFER(T1, src=S, qty=3)` | S | **O1**（源侧继承） | **T1** | **S** |
| `CONSUME(O3, 1)` on T | T | **T1** | `None` | `None` |

**重建后校验**：源预留 `origin = O1` ✓；目标预留 `origin = T1` ✓、`parent = S` ✓。

---

## 3. P1-1：C5 适配 TRANSFER 创建的目标预留

### 3.1 引入 `created_gen`

```
res.created_gen = 创建记录的 gen
                = RESERVE.gen        （若由 RESERVE 创建）
                = TRANSFER.gen       （若由 TRANSFER 目标侧创建）
```

### 3.2 C5 拆成三条

| 编号 | 条件 | 含义 |
|---|---|---|
| **C5a** | `CONSUME.gen ≥ res.created_gen` | 后续消费不得早于创建代际 |
| **C5b** | `TRANSFER.gen ≥ source.created_gen` | 不得用旧代际转移新代际创建的预留 |
| **C5c** | 目标 `created_gen = TRANSFER.gen`，其后 `CONSUME.gen ≥ TRANSFER.gen` | 旧代际不得消费新代际创建的目标 |

### 3.3 四组案例

| # | 构造 | 判定 |
|---|---|---|
| C5-1 | `RESERVE(O1)@gen5` → `CONSUME@gen5` | **PASS** |
| C5-2 | `RESERVE(O1)@gen5` → `CONSUME@gen4` | **FAIL**（C5a） |
| C5-3 | `TRANSFER(T1)@gen6` 建目标 → `CONSUME@gen6` | **PASS**（C5c） |
| C5-4 | 同上，但 `CONSUME@gen5` | **FAIL**（旧代际消费新目标） |
| C5-5 | 源 `created_gen=6`，`TRANSFER@gen5` | **FAIL**（C5b） |

---

## 4. P1-2：ID_CONFLICT 分类统一

| 类 | 是否业务结果 | 是否进 `result_index` | 归入 |
|---|---|---|---|
| 普通业务拒绝 | ✅ 是（意图被裁） | ✅ | `result_index` |
| 上下文拒绝 | ❌ 否 | ❌ | `context_log` |
| `operation_id` 冲突 | ❌ 否（原操作已有结果） | ❌ | `conflict_log` |

**同步改动**：拒绝分类表（§7.5.2）、Event 定义（`rejection_class`）、rebuild 伪代码（§8.3）三处已一致。

---

## 5. 影响面

| 文档 | 改动 |
|---|---|
| Ledger §4 Event | 新增 `target_origin_request_id`、`rejection_class`；明确 `parent_reservation_id` 作用域仅 TRANSFER |
| Ledger §4.1 | TRANSFER 行改为双字段表达 |
| Ledger §4.2 | C4 的 ② 改读 `target_origin_request_id` |
| Ledger §7.5.2 / §7.6 | 分类表与幂等测试保持；新增 §7.7 R5–R10 |
| Ledger §8.1–8.3 | 四条日志 + `rejection_class` 分派 + 重写伪代码 |
| Ledger §9 | C5 → C5a/C5b/C5c；C4 读双字段 |
| Model | 引用自动跟随 §9（C5a–C5c） |
| Conflicts | 新增 D39（`context_log` 是否需保留上限） |

---

## 6. 仍未解决

| # | 事项 |
|---|---|
| D20 | `UNKNOWN_TTL`（仅告警） |
| D21 | 上下文拒绝是否计入 `records`/`trace_hash`（建议计入审计、不计入幂等） |
| D22 | C 编号是否并入 R 编号 |
| D34 | 消耗型未用预留到期：作废 or 退回 |
| D35 | 占用型终止占用确认 |
| D36 | 指纹字段版本化 |
| D37 | `CLOSED_MIXED` 是否拆明细 |
| D38 | 拒绝分类表是否完备 |
| **D39** | `context_log` 是否需要保留上限（上下文拒绝可能高频） |
| D1/D2 | **已由架构负责人单独决策，本轮不涉及** |
| D6/D9/D17–D19 | 未触碰 |

---

## 7. 本轮没有做的事

| 未做 | 证据 |
|---|---|
| 未改源代码 | `hara_sim/**` 零改动 |
| 未改测试 / 场景 / `features.json` / 依赖 | 全部未动 |
| 未实现 Ledger | 全为设计 |
| 未触碰 Safety / Arbiter / Executor | 无 |
| 未处理 D6/D9/D17–D19；未动 D1/D2（已单独决策） | 原样 |

---

## 8. 验收自查

| 验收点 | 结果 |
|---|---|
| 拒绝分类是否进 Event | ✅ `rejection_class` 三值 |
| rebuild 是否按类分派 | ✅ 四条日志 + 伪代码 |
| 上下文拒绝是否不再覆盖 APPLIED | ✅ R5/R6/R10 |
| 业务拒绝是否仍固化 | ✅ R7 |
| 上下文拒绝后换 gen 能否执行 | ✅ §7.5.3 规则 3 + R5/R6 |
| TRANSFER 是否一个字段一个值 | ✅ 双字段 |
| 源仍为 O1、目标仍为 T1 | ✅ §2.4 字段表 |
| C5 是否适配 TRANSFER | ✅ C5a/b/c + 五组案例 |
| ID_CONFLICT 是否统一 | ✅ §4 表 |
