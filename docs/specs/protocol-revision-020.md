# HARA 协议修订记录 020

> 日期：2026-11-29
> 范围：拒绝三分类最终统一、`ledger_seq` 事件顺序权威化
> 性质：**设计修订，未实施任何代码**。前置包：`docs/packages/019-20261129.md`

---

## 0. 一句话

019 说"已统一分类"，正文却把 `id_conflict` 同时写进 BUSINESS 与 ID_CONFLICT；重建又按 `(at_us, event_id)` 排序，而 `event_id` 根本没有排序语义。020 把分类改成**互斥三类**，并引入 **`ledger_seq`** 作为唯一权威顺序。

---

## 1. P0-1：`id_conflict` 的归属

### 1.1 019 的矛盾原文

| 位置 | 原文 |
|---|---|
| §7.5.2 | 业务拒绝：`insufficient` / … / `no_unknown_to_reconcile` / **`id_conflict`** |
| §8.2 | `ID_CONFLICT` 独立一类，进 `conflict_log` |

同一份文档，`id_conflict` 被归到两类。修订记录还写着"已统一"——**记录与正文不符**。

### 1.2 020 定稿：三类互斥

| 类 | 唯一归属日志 | 是否固化业务结果 | 是否覆盖原结果 |
|---|---|---|---|
| **BUSINESS** | `result_index` | ✅ | — |
| **CONTEXT** | `context_log` | ❌ | 不涉及 |
| **ID_CONFLICT** | `conflict_log` | ❌ | **不得覆盖** |

`id_conflict` **只属 ID_CONFLICT**，已从 BUSINESS 列表移除。

### 1.3 匹配校验

`rejection_class` 与 `reason` 必须落在同一行；不匹配 → `anomalies`，**不改变任何索引**（错的是记录，不是事实）。

### 1.4 四组正反案例

| # | 序列 | `result_index` | 日志 | 判定 |
|---|---|---|---|---|
| B1 | `BUSINESS(insufficient)` 首次 | `BUSINESS_REJECTED:insufficient` | — | **PASS** |
| B2 | `CONTEXT(stale_gen)` → 新 gen APPLIED | `APPLIED` | `context_log` 1 | **PASS** |
| B3 | APPLIED → `ID_CONFLICT` | 首次 `APPLIED` | `conflict_log` 1 | **PASS** |
| B4 | `rejection_class=CONTEXT` 但 `reason=insufficient` | 不变 | `anomalies: bad_class_reason` | **FAIL** |

---

## 2. P0-2：`ledger_seq` 权威顺序

### 2.1 019 的排序为什么不成立

```python
sorted(events, key=(at_us, event_id))
```

| 字段 | 语义 | 能否定序 |
|---|---|---|
| `at_us` | 仿真时间，**允许重复** | ❌ 同一时刻无先后 |
| `event_id` | 全局唯一标识 | ❌ 唯一 ≠ 有序（`ev-9` 可能晚于 `ev-10` 追加） |

后果：同一 `at_us` 下"先拒后成"可能被重建成"先成后拒"，**业务结论翻转**。

### 2.2 修法：`ledger_seq`

```python
ledger_seq: int   # LEDGER_GENERATED，从 1 起，连续 +1，等同追加顺序
```

八条规则：

1. 由 Ledger 生成，调用方不得提供；
2. 每条**成功追加**的事件一个；
3. 严格单调，从 1 起，步长 1，不允许空洞；
4. 重建**只按它排序**；
5. `at_us` 仍是仿真时间，不再定序；
6. `event_id` 仍是唯一标识，不要求有序；
7. 重建检查**重复 / 缺口 / 乱序**，任一违反 → `anomalies` + 整体 FAIL；
8. **被拒操作也占一个 `ledger_seq`**（它也追加了记录）。

**核心约束**：重建不得重排出与原追加顺序不同的业务结果——`ledger_seq` 就是追加顺序本身，因此天然满足。

### 2.3 五组案例

| # | 构造 | 重建顺序 | `result_index` | 日志 | 数量 | 判定 |
|---|---|---|---|---|---|---|
| O1 | 同 `at_us`：CONTEXT(seq10) → APPLIED(seq11) | 10→11 | `APPLIED` | `context_log`1 | consumed=2 | **PASS** |
| O2 | 同 `at_us`：APPLIED(seq20) → 重复(seq21) | 20→21 | 首次 `APPLIED` | `anomalies: duplicate` | consumed=2 | **PASS** |
| O3 | 同 `at_us`：APPLIED(seq30) → ID_CONFLICT(seq31) | 30→31 | 首次 `APPLIED`（未覆盖） | `conflict_log`1 | consumed=2 | **PASS** |
| O4 | seq 40 重复 | 40→40 | 只留首个 | `anomalies: gap_or_dup` | consumed=1 | **FAIL** |
| O5 | seq 50 → 52（缺 51） | 50→52 | 只留首个 | `anomalies: gap_or_dup` | consumed=1 | **FAIL** |

**O4/O5 为什么必须 FAIL 而不是跳过**：缺一条 seq 意味着重建看到的世界与真实世界不同，由此推出的守恒、幂等结论都不再有保证。

---

## 3. 检查器变更

| 编号 | 变更 |
|---|---|
| C6 | 附加：`rejection_class` 与 `reason` 必须匹配 |
| **C14（新增）** | 事件顺序完整性：`ledger_seq` 从 1 起连续、唯一、严格递增；重建按它排序 |

---

## 4. 影响面

| 文档 | 改动 |
|---|---|
| Ledger §4 Event | 新增 `ledger_seq`；`event_id` 注明"不承担排序语义" |
| Ledger §7.5.2 | BUSINESS 列表移除 `id_conflict`；新增三类互斥表 |
| Ledger §8.3 | 伪代码改为按 `ledger_seq` 排序 + 连续性校验 |
| Ledger §8.4 | 新增：为什么不能按 `(at_us, event_id)`、八条规则、五组案例 O1–O5 |
| Ledger §9 | 新增 C14；C6 附加分类匹配 |
| Ledger §11 | 新增 D40 |
| Model | 引用跟随（事件与重建顺序） |
| Conflicts | D40 状态 |

---

## 5. 仍未解决

| # | 事项 |
|---|---|
| D20 | `UNKNOWN_TTL` |
| D21 | `REJECTED` 是否计入 `records`/`trace_hash` |
| D22 | C 编号是否并入 R 编号 |
| D34 | 消耗型未用预留到期 |
| D35 | 占用型终止占用确认 |
| D36 | 指纹字段版本化 |
| D37 | `CLOSED_MIXED` 是否拆明细 |
| D38 | 拒绝分类表完备性 |
| D39 | `context_log` 上限 |
| **D40** | `ledger_seq` 是否需跨进程持久（当前进程内从 1 起，重启后旧账不可比） |
| D1/D2 | **已由架构负责人单独决策，本轮不涉及** |
| D6/D9/D17–D19 | 未触碰 |

---

## 6. 本轮没有做的事

| 未做 | 证据 |
|---|---|
| 未改源代码 | `hara_sim/**` 零改动 |
| 未改测试 / 场景 / `features.json` / 依赖 | 全部未动 |
| 未实现 Ledger | 全为设计 |
| 未触碰 Safety / Arbiter / Executor | 无 |
| 未动 D1/D2 的正式裁决 | 仅注明"不涉及" |

---

## 7. 验收自查

| 验收点 | 结果 |
|---|---|
| `id_conflict` 是否只属一类 | ✅ 仅 ID_CONFLICT |
| BUSINESS 列表是否已移除它 | ✅ |
| 三类是否各有唯一归属日志 | ✅ 表 |
| 分类与 reason 不匹配是否进 anomalies | ✅ B4 |
| 是否引入 `ledger_seq` | ✅ Event + 规则八条 |
| 重建是否只按 `ledger_seq` | ✅ §8.3 伪代码 |
| `at_us` / `event_id` 是否降级 | ✅ 不定序 / 不要求有序 |
| 重复、缺口、乱序是否被检出 | ✅ O4/O5 + C14 |
| 五组顺序案例是否齐全 | ✅ O1–O5 含顺序/索引/日志/数量/判定 |
| 正反分类案例 | ✅ B1–B4 |
