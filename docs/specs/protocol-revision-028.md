# HARA 协议修订记录 028

> 日期：2026-11-29
> 基线：`b7d1241a1b6b5caeb7dd35da7e357b14744fef51`（027 冻结版本）
> 范围：RELEASE / TRANSFER / MARK_UNKNOWN 在 `fold()` 重建路径中的失败副作用
> 性质：实现修订（源码 + 测试 + 文档）。未接入 Executor，未推进 Fencing。

---

## 0. 一句话

027 只把 **RECONCILE** 的校验提到了 `events_by_res` 写入之前，另外三类操作仍是"先记溯源、后做检查"——校验失败时事件已进入有效溯源记录，业务状态却没变。028 把闸门推广到四类。

---

## 1. 问题的确切位置（027 版本）

`_apply()` 在 027 之后的结构：

```python
r = d.reservations[rid]
# 归属校验（026）
if e.kind == KIND_RECONCILE:          # ← 只有 RECONCILE 有闸门
    bad = _reconcile_precheck(...)
    ...
d.events_by_res.setdefault(rid, []).append(e)   # ← 三类事件先写这里
p = d.pool[...]

elif e.kind == KIND_RELEASE:
    ... else: anomalies.append(("illegal_from_bucket"...)); return False   # ← 检查在写入之后
elif e.kind == KIND_TRANSFER:
    if tgt_id in d.reservations: ...; return False                        # ← 同上
elif e.kind == KIND_UNKNOWN:
    if ubid in d.batches: ...; return False                               # ← 同上
```

后果：`illegal_from_bucket`、`duplicate_creation_id`、`duplicate_unknown_batch_id` 三条失败路径都会在 `events_by_res` 里留下一条本不该存在的"有效溯源"。

### 1.1 关于 `events_by_res` 的语义（先核对再改）

`resource-ledger-spec.md` 与 026/027 的实现口径一致：`events_by_res` 是**有效业务溯源**——记录"这条预留上真实发生过的操作"，供 C4 校验 origin 继承与转移链。它**不是**失败审计日志；失败审计由 `anomalies` + `not_applied` 承担。

因此 028 的判据是：**失败事件只能进 `anomalies` / `not_applied`，不得进 `events_by_res`。**

---

## 2. 修法：统一前置闸门

```python
if e.kind in (KIND_RECONCILE, KIND_RELEASE, KIND_TRANSFER, KIND_UNKNOWN):
    bad = _op_precheck(d, e, r)
    if bad is not None:
        d.anomalies.append(bad)
        return False                  # 尚未写入任何东西
d.events_by_res.setdefault(rid, []).append(e)
```

`_op_precheck()` 按操作分派：

| 操作 | 检查（全部在任何写入之前） | 失败 anomaly |
|---|---|---|
| RELEASE | `from_bucket ∈ {reserved, occupied}`；`qty > 0`；`qty ≤ 对应 bucket` | `illegal_from_bucket` / `release_invalid_qty` / `release_over_bucket` |
| TRANSFER | target id 非空且唯一；`target` aid 非空；`qty > 0`；`qty ≤ source.reserved_remaining` | `transfer_invalid_target` / `duplicate_creation_id` / `transfer_invalid_qty` / `transfer_insufficient` |
| MARK_UNKNOWN | batch id 非空且唯一；`source_bucket ∈ {reserved, occupied}`；`qty > 0`；`qty ≤ 对应 bucket` | `unknown_invalid_batch_id` / `duplicate_unknown_batch_id` / `illegal_source_bucket` / `unknown_invalid_qty` / `unknown_over_bucket` |
| RECONCILE | 027 的 8 项，原样保留 | `reconcile_*` |

**anomaly 命名兼容性**：故意沿用 `illegal_from_bucket`、`duplicate_creation_id`、`duplicate_unknown_batch_id` 三个旧名字，使 C7 / C12 的既有语义与测试不受影响。

分支代码因此变成**纯应用**：RELEASE 的 `else` 直接当 `occupied` 处理，TRANSFER 不再查重，MARK_UNKNOWN 不再查重。

---

## 3. 失败语义（四类操作统一）

| 要求 | 实现 |
|---|---|
| `_apply()` 返回 False | ✅ |
| `fold()` 记入 `not_applied` | ✅ |
| 不进 APPLIED | ✅ |
| 不进 `result_index` | ✅ |
| 不改六桶 / 池余额 | ✅ |
| 不建 target reservation / batch | ✅ |
| 不污染 `events_by_res` | ✅（校验前置于写入） |
| 保留 anomaly 审计 | ✅ |

---

## 4. 新增测试（组 25，52 条）

每条负控制检查 4 项：有 anomaly / 不入 `result_index` / 入 `not_applied` / **全状态快照不变**。

| # | 构造 | 结果 |
|---|---|---|
| 25.1 | RELEASE `from_bucket="unknown"` | 4/4 |
| 25.2 | RELEASE 9 > reserved 5 | 4/4 |
| 25.3 | RELEASE `qty=0` | 4/4 |
| 25.4 | TRANSFER target id 已存在 | 4/4 |
| 25.5 | TRANSFER 6 > reserved 5 | 4/4 |
| 25.6 | TRANSFER target aid 为空 | 4/4 |
| 25.7 | TRANSFER target id 为空 | 4/4 |
| 25.8 | MARK_UNKNOWN 批次 ID 重复 | 4/4 |
| 25.9 | MARK_UNKNOWN 9 > reserved 5 | 4/4 |
| 25.10 | MARK_UNKNOWN `source_bucket="unknown"` | 4/4 |
| 25.11 | MARK_UNKNOWN `qty=0` | 4/4 |
| 25.12–25.14 | RELEASE / TRANSFER / MARK_UNKNOWN 正控制（六桶与批次断言） | 通过 |
| 25.15 | 三种正控制后 C1a–C14 全通过（3 条） | 通过 |
| 25.16–25.17 | 实时 API 超额同样被拒 | 通过 |

### 4.1 快照口径升级

028 §六 要求"检查 `events_by_res` 的**实际内容**，而不只是长度"。`_state_of()` 已从 `{k: len(v)}` 改为 `{k: [event_id, ...]}`——这条改动同时加强了 021 / 023 / 026 / 027 已有的"零副作用"断言。

---

## 5. 连带修正的旧测试（4 条，必须说明）

028 让"通过 fold 造出非法状态"不再可能，三条旧负控制因此失去触发路径：

| 测试 | 原断言 | 改后 |
|---|---|---|
| 16.1 | `TRANSFER qty=10` 生效 → C4 报红 | 16.1a 被拒（`transfer_insufficient`）/ 16.1b 未创建 target / 16.1c 合法转移 C4 不误报 / 16.1d **注入**目标数量不符 → **C9** 报红 |
| 16.2 | 同上 → C3d 报红 | **注入** `transferred_out_total = -1` → C3d 报红 |
| 22.1–22.5 | `RELEASE 10` 生效 → reserved=-5 | 22.0 释放被拒；再**注入** `reserved=-5, available=85` 复现同一状态，验证 C1a/C2/C3a 三绿、C2b 红 |

**这不是弱化**：检查器的能力仍被证明，只是从"靠非法事件造状态"改为"注入状态直接验检查器"，同时新增了"fold 拒绝该事件"的断言。

---

## 6. 测试结果

| 套件 | 条数 | 失败 |
|---|---|---|
| `tests/test_ledger.py` | **271**（027 的 215 + 组 25 的 52 + 16/22 改写净增 4） | **0** |
| `tests/run_tests.py` | **50** | **0** |
| 32 场景 | 27 PARTIAL / 5 FAIL（负控制，预期） | — |

---

## 7. 未改动

| 项 | 状态 |
|---|---|
| RECONCILE 的 027 修复 | 未改，`_reconcile_precheck` 原样被 `_op_precheck` 委派 |
| 归属校验（026） | 未改 |
| 幂等 / 三类拒绝 / 六桶 / C1a–C14 | 未改 |
| 规范 `resource-ledger-spec.md` | 未修改（本轮只收紧实现，未新增 checker） |
| D41 / D42 | 未裁决、未修改 |

---

## 8. 变更文件

| 文件 | 类型 |
|---|---|
| `hara_sim/ledger.py` | 修改（新增 `_op_precheck`、闸门扩展到四类、三分支改纯应用） |
| `tests/test_ledger.py` | 修改（新增组 25、16/22 改写、`_state_of` 含溯源内容） |
| `docs/specs/protocol-revision-028.md` | 新增 |
| `docs/specs/ledger-test-report-028.md` | 新增 |
| `docs/README.md` | 修改（索引） |

**未修改**：`modules.py`、`agents.py`、`risk.py`、`runtime.py`、`run.py`、`scenarios/**`、`features.json`、依赖、规范文件。
