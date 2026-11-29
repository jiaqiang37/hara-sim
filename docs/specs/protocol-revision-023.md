# HARA 协议修订记录 023

> 日期：2026-11-29
> 范围：Resource Ledger 双审计（GPT + Opus 5.5）问题合并修复
> 性质：**实现修订**（源码 + 测试 + 文档）。未接入 Executor。

---

## 0. 一句话

两份审计指出的问题里，**代际约束只在重建时检查**是最实质的一条——账本会接受"过去操作未来"并写进日志，只在事后 `rebuild()` 报红。023 把所有校验前移到**状态变更之前**，并补齐归属、负桶、CONTEXT 幂等、创建 ID 唯一四类缺口。

---

## 1. 输入审计

| 来源 | 关键结论 | 状态 |
|---|---|---|
| Opus 5.5（`docs/specs/ledger-audit-external-20261129.md`） | 3 个 P0 + 5 个 P1 + 4 个 P2 | 已逐条处理（§3） |
| GPT 审计（同轮） | 与上高度重叠：代际实时性、检查器数据来源、C4/C5c/C10 | 已合并 |

**共同核心**：`consume/release/transfer/mark_unknown/reconcile` 只校验 `gen >= current_gen`，**没校验 `gen >= 预留的 created_gen`**。

---

## 2. 修复项与证据

### 2.1 代际实时校验（P0）

| 项 | 修复 |
|---|---|
| 五类操作统一前置 | 新增 `Ledger._guard()`：归属 → 代际 → 业务，**全部在 `_append` 之前** |
| `gen < current_gen` | 拒绝 `CONTEXT/stale_gen` |
| `gen < r.created_gen` | 拒绝 `CONTEXT/gen_too_old_for_reservation`（新增原因） |
| `current_gen` 单调 | `set_gen()` 遇回退直接 `raise LedgerError` |
| TRANSFER 目标代际 | 目标 `created_gen = TRANSFER.gen`（`_apply` 里写入），C5c 独立校验 |

**证据**：测试 11.1–11.9。其中 11.2 直接复现了审计里的场景（`created_gen=5`、操作 `gen=4` → 拒绝且桶不变）。

### 2.2 归属校验（P0）

| 校验 | 失败原因 |
|---|---|
| 预留不存在 | `reservation_not_found` |
| `resource` 与预留不符 | `resource_mismatch` |
| `pool` 与预留不符 | `pool_mismatch` |
| `aid` 非所有者 | `not_owner` |

**关键**：账本更新目标由**预留自身**决定，调用参数只做校验、不决定目标。
**证据**：测试 12.1–12.6（含"误用后另一池 reserved 仍为 0"）。

### 2.3 六桶非负（P0）

新增 **C3d**：六个桶逐个 `≥ 0`。C3c（和 == qty）保留。
**证据**：测试 13.2/13.3 —— 构造 `reserved -5 / consumed +5`（**总和不变**），C3c 仍 PASS，**C3d 必须 FAIL**。

### 2.4 CONTEXT 与幂等（P0）

| 场景 | 旧行为 | 新行为 |
|---|---|---|
| 同 op、同参数、新 gen | 可执行 | 可执行（不变） |
| 同 op、**异参数**、CONTEXT 后重试 | **可执行（绕过冲突）** | **`ID_CONFLICT`** |
| 已判冲突、同指纹再调 | 追加重复冲突事件 | 返回首次冲突（`replay`） |

实现：`Derived.context_fp[op]` 记录上下文拒绝的指纹，`_idem()` 三路判定（result_index → context_fp → conflict_index）。
**证据**：测试 14.3（异参数冲突）、14.5（同参数新 gen 执行）。

### 2.5 创建 ID 唯一（P0）

| 项 | 处理 |
|---|---|
| 重复 `reservation_id`（RESERVE 或 TRANSFER 目标） | `anomalies: duplicate_creation_id`，**不覆盖已有预留** |
| 重复 `unknown_batch_id` | `anomalies: duplicate_unknown_batch_id`，不覆盖批次 |
| 检查器 | C7 同时覆盖事件 ID 与创建 ID |

**证据**：测试 15.1–15.5（15.2 验证 `qty` 仍是首个预留的 2，没被 3 覆盖）。

### 2.6 检查器补强（P1）

| 编号 | 变更 | 证据 |
|---|---|---|
| **C3d** | 新增：六桶逐个非负 | 13.3 |
| **C4** | 补数量约束：累计转出 ≤ 父预留 `qty`、目标 `qty` ≤ 父 `qty`；后续事件（CONSUME/RELEASE/UNKNOWN/RECONCILE）必须继承 origin，**TRANSFER 作为创建事件豁免** | 16.1 |
| **C5a/b/c** | 三者独立实现（C5c 校验目标 `created_gen == TRANSFER.gen`） | 16.3 |
| **C10** | 由 `reconciled > 1` 改为 **`reconciled ∉ {0,1}`** | 16.4 / 16.5 |
| **C11** | 拆两义：① 日志损坏（同 op 异指纹 APPLIED → `replay_conflict`）② 冲突必须有首次结果或上下文记录 | 16.6 / 16.7 |
| **C2/C3a** | `available` 改为**纯累加**（`fold` 不再事后重算），两检查器校验存储值才有意义 | 16.8 |

---

## 3. 与两份审计的逐条对照

| 审计项 | 023 处置 |
|---|---|
| Opus P0-1/2/3（consume/release/mark_unknown 缺 created_gen） | 已修（`_guard`） |
| Opus P1-1/2（transfer/reconcile 同样缺） | 已修 |
| Opus P1-3/4（available 重算 vs 累加、注释矛盾） | 改为纯累加；注释与实现一致 |
| Opus P1-5（C10 边界 `>1`） | 改为 `∉{0,1}` |
| Opus P2-2（C4 缺数量） | 已补 |
| Opus P2-3（C5c 未独立） | 已独立 |
| Opus P2-4（C11 范围窄） | 已拆两义 |
| Opus T1（缺实时拒绝测试） | 新增 11.x |
| Opus T2（缺 TRANSFER 超限测试） | 新增 12.x 与既有多处 |
| GPT：归属/跨池/跨资源未校验 | 已补 12.x |
| GPT：负桶未单独检查 | 已补 C3d |

**未处置（明确保留）**：
- `occupied` 桶无业务路径（占用型未实现，符合第一阶段范围）
- `event_id` 为 `ev-N` 形式，跨进程可能重复（D40 范畴）
- `fingerprint()` 不支持浮点（当前 qty 全为 int）

---

## 4. 测试结果

| 套件 | 条数 | 失败 |
|---|---|---|
| `tests/test_ledger.py` | **101**（原 65 + 新增 36） | **0** |
| `tests/run_tests.py`（含 32 场景） | **50** | **0** |

新增测试覆盖：代际实时拒绝 9 条、归属 6 条、负桶 3 条、CONTEXT 幂等 5 条、创建 ID 5 条、检查器 8 条。

---

## 5. 未做（边界）

| 项 | 状态 |
|---|---|
| 接入 Executor | **未接入**（`run.py` 仍不 import ledger） |
| 占用型 ram/slot | 未实现 |
| 持久化 / 跨进程 | 无 |
| Safety / Arbiter / Fencing / Resilience | 未触碰 |
| 资源类型范围 | 仍是 cpu/bus |

---

## 6. 变更文件

| 文件 | 类型 |
|---|---|
| `hara_sim/ledger.py` | 修改（`_guard`、`set_gen`、`_idem`、`_apply` 累加、C3d/C4/C5c/C10/C11） |
| `tests/test_ledger.py` | 修改（新增 6 组 36 条） |
| `docs/specs/protocol-revision-023.md` | 新增（本文件） |
| `docs/specs/ledger-test-report-023.md` | 新增（测试报告） |
| `docs/packages/023-20261129.md` | 新增（提交包） |
| `docs/README.md` | 修改（索引） |

**未修改**：`modules.py`、`agents.py`、`risk.py`、`runtime.py`、`run.py`、`scenarios/**`、`features.json`、依赖文件。
