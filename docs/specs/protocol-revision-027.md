# HARA 协议修订记录 027

> 日期：2026-11-29
> 基线：`3019476bea81e128e35ce7c54f839f4055ed0ef8`（026 冻结版本）
> 范围：`_apply()` 的 RECONCILE 分支
> 性质：实现修订（源码 + 测试 + 文档）。未接入 Executor，未推进 Fencing。

---

## 0. 一句话

`Ledger.reconcile()` 在实时路径上有 7 道校验，`_apply()` 的 RECONCILE 分支却**一道都没有**——只要日志里塞进一条 RECONCILE，重建就照单全收：批次可以是别人的、数量可以不符、同一批可以对账两次、`unknown` 可以减成负数。

---

## 1. 补上的前置校验（8 项）

校验函数独立为 `_reconcile_precheck(d, e, r)`，返回 `None`（通过）或 anomaly 元组（失败）。

| # | 校验 | 失败 anomaly |
|---|---|---|
| 1 | `unknown_batch_id` 存在 | `reconcile_batch_missing` |
| 2 | batch 的 `reservation_id` == 事件 `reservation_id` | `reconcile_batch_foreign` |
| 3 | batch 尚未被对账（`reconciled == 0`） | `reconcile_duplicate` |
| 4 | `unknown_qty > 0` | `reconcile_invalid_qty` |
| 5 | `unknown_qty == batch["qty"]` | `reconcile_qty_mismatch` |
| 6 | `0 <= confirmed_qty <= unknown_qty` | `reconcile_invalid_confirm` |
| 7 | `r.unknown_remaining >= uq` 且 `pool.unknown >= uq` | `reconcile_unknown_insufficient` |
| 8 | aid / resource / pool / 代际 | 沿用 026 的 `attribution_mismatch` 与 C5a |

---

## 2. 关键结构改动：校验必须早于**任何写入**

### 2.1 第一次改错的地方

026 的 `_apply()` 结构是：

```python
r = d.reservations[rid]
# 归属校验
d.events_by_res.setdefault(rid, []).append(e)   # ← 已经写进去了
p = d.pool[...]
...
elif e.kind == KIND_RECONCILE:
    # 校验放这里
```

我最初把 8 项校验放在 `elif` 分支里，结果"零副作用"负控制 **6 条全红**——因为坏事件已经污染了 `events_by_res`（溯源表长度变了）。

### 2.2 修法

校验提到 `events_by_res` 写入**之前**：

```python
r = d.reservations[rid]
# 归属校验（026）
if e.kind == KIND_RECONCILE:            # 027
    bad = _reconcile_precheck(d, e, r)
    if bad is not None:
        d.anomalies.append(bad)
        return False                     # 此时尚未写入任何东西
d.events_by_res.setdefault(rid, []).append(e)
...
elif e.kind == KIND_RECONCILE:           # 只做应用
```

这符合 027 §四 的要求："不得加入有效的 `events_by_res` 溯源记录"。

---

## 3. 负控制（10 类，全部直接构造 Event 调 `fold`）

每条检查 4 项：anomaly 存在 / 不入 `result_index` / 入 `not_applied` / **零副作用**。

零副作用判定：把「含坏事件的日志」与「不含该事件的日志」分别 fold，比较六桶、四个池字段、批次表、溯源表长度、`result_index`——必须完全相同。

| # | 构造 | 结果 |
|---|---|---|
| 24.1 | batch 不存在（`ub-999`） | 4/4 PASS |
| 24.2 | batch 属于另一预留（`res-2` 存在，批次属 `res-1`） | 拒绝 + 无结果 |
| 24.3 | `unknown_qty` 小于批次（2 < 3） | 4/4 PASS |
| 24.4 | `unknown_qty` 大于批次（4 > 3） | 4/4 PASS |
| 24.5 | `unknown_qty = 0` | 4/4 PASS |
| 24.6 | `unknown_qty = -3` | 4/4 PASS |
| 24.7 | `confirmed_qty > unknown_qty`（4 > 3） | 4/4 PASS |
| 24.8 | `confirmed_qty = -1` | 4/4 PASS |
| 24.9 | 同一批次第二次对账 | `reconcile_duplicate`，`reconciled` 停在 1 |
| 24.10 | 预留 `unknown_remaining` 不足（状态下注） | 拒绝 + 零副作用 |
| 24.11 | 池 `unknown` 不足（状态下注） | 拒绝 + 零副作用 |

**24.10 / 24.11 用状态下注的原因**：正常路径下 `r.unknown_remaining` 恒等于未对账批次之和，这两条防御性检查在日志层面不可达。为证明它们真的生效，用 `deepcopy` 注入非法状态后直接调 `_apply`。

## 4. 正控制

| # | 检查 | 结果 |
|---|---|---|
| 24.12 | 合法对账生效，六桶 `(2,0,2,0,1,0)` | ✅ |
| 24.13 | 批次标记 `reconciled == 1` | ✅ |
| 24.14 | 合法对账后 C1a–C14 全通过 | ✅ |
| 24.15 | 实时接口同样拒绝 `unknown_qty` 不符 | ✅ |

---

## 5. 连带修正的旧测试（必须说明）

027 让"C10 靠两次对账都生效来触发"这条路**不可达**了——fold 现在拒绝第二次。两条旧测试因此由红转绿需要改口径：

| 测试 | 原断言 | 改后 |
|---|---|---|
| 8.9 | `C10 is False`（依赖坏状态） | 8.9a 第二次被拒且 `reconciled==1`；8.9b 该路径下 C10 PASS；8.9c **注入** `reconciled=2` → C10 仍能报红 |
| 16.4 | 同上 | 16.4a 同上；16.4b 注入后 C10 报红 |

**这不是弱化断言**：C10 的有效性用注入方式继续验证，同时新增了"fold 拒绝重复对账"的断言。

---

## 6. 测试结果

| 套件 | 条数 | 失败 |
|---|---|---|
| `tests/test_ledger.py` | **215**（原 173 + 024 组 39 + 8.9/16.4 改写 +3） | **0** |
| `tests/run_tests.py` | **50** | **0** |
| 32 场景 | 27 PARTIAL / 5 FAIL（负控制，预期） | — |

---

## 7. 未改动

| 项 | 状态 |
|---|---|
| D41 / D42 | 未裁决、未修改 |
| 其他五类事件的语义 | 未改（仅 RECONCILE 分支） |
| 归属校验（026） | 未改，RECONCILE 仍受其约束 |
| 六桶恒等 / C1a–C14 / C2b | 未改 |
| 规范 `resource-ledger-spec.md` | **未修改**（本轮无新增 checker，不涉及规范变更） |

---

## 8. 变更文件

| 文件 | 类型 |
|---|---|
| `hara_sim/ledger.py` | 修改（新增 `_reconcile_precheck`、校验前移到写入之前、分支简化） |
| `tests/test_ledger.py` | 修改（新增 24 组、8.9/16.4 改写） |
| `docs/specs/protocol-revision-027.md` | 新增 |
| `docs/specs/ledger-test-report-027.md` | 新增 |
| `docs/README.md` | 修改（索引） |

**未修改**：`modules.py`、`agents.py`、`risk.py`、`runtime.py`、`run.py`、`scenarios/**`、`features.json`、依赖、规范文件。
