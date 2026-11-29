# Ledger 测试报告（028 修复后）

> 日期：2026-11-29
> 被测：`hara_sim/ledger.py`（028 修订）
> 测试：`tests/test_ledger.py` · **271 条 / 失败 0**
> 回归：`tests/run_tests.py` · **50 条 / 失败 0**（含 32 场景）

---

## 1. 组 25：三类操作的失败路径（52 条）

每条负控制 4 项断言：有 anomaly / 不入 `result_index` / 入 `not_applied` / **全状态快照不变**。

快照包含：六桶、四个池字段、批次表、**`events_by_res` 的实际事件 ID 列表**、`result_index`。

### 1.1 RELEASE

| # | 构造 | 结果 |
|---|---|---|
| 25.1 | `from_bucket="unknown"` | 4/4 PASS |
| 25.2 | `qty=9` > reserved 5 | 4/4 PASS |
| 25.3 | `qty=0` | 4/4 PASS |

### 1.2 TRANSFER

| # | 构造 | 结果 |
|---|---|---|
| 25.4 | target id 已存在（`res-1`） | 4/4 PASS |
| 25.5 | `qty=6` > reserved 5 | 4/4 PASS |
| 25.6 | target aid 为空 | 4/4 PASS |
| 25.7 | target reservation_id 为空 | 4/4 PASS |

### 1.3 MARK_UNKNOWN

| # | 构造 | 结果 |
|---|---|---|
| 25.8 | batch ID 重复（`ub-1`） | 4/4 PASS |
| 25.9 | `qty=9` > reserved 5 | 4/4 PASS |
| 25.10 | `source_bucket="unknown"` | 4/4 PASS |
| 25.11 | `qty=0` | 4/4 PASS |

### 1.4 正控制（语义未变）

| # | 检查 | 实际 |
|---|---|---|
| 25.12 | RELEASE 2 → 六桶 `(3,0,0,0,2,0)` | ✅ |
| 25.13 | TRANSFER 3 → 源 `(2,0,0,0,0,3)`、目标 `(3,0,0,0,0,0)` | ✅ |
| 25.14 | MARK_UNKNOWN 2 → 六桶 `(3,0,0,2,0,0)`、批次 `reconciled=0` | ✅ |
| 25.15 | 三者之后 C1a–C14 全通过（3 条） | ✅ |
| 25.16 | 实时 RELEASE 超额被拒 | ✅ |
| 25.17 | 实时 TRANSFER 超额被拒 | ✅ |

---

## 2. 快照口径升级

`_state_of()` 原来比较 `{k: len(events_by_res[k])}`，改为 `{k: [event_id, ...]}`。

**为什么重要**：长度相等但内容不同（例如"错事件替换了正确事件"）在旧口径下会被判为"无副作用"。028 之后，21.x / 24.x / 25.x 全部用内容比对。

---

## 3. 旧测试改写（4 条 → 9 条）

| 原 | 现 | 触发原因 |
|---|---|---|
| 16.1 | 16.1a / 16.1b / 16.1c / 16.1d | TRANSFER 超额不再能生效，改"拒 + 注入 C9" |
| 16.2 | 16.2（注入负桶 → C3d） | 同上 |
| 22.1–22.5 | 22.0 + 22.1–22.5（注入 reserved=-5） | RELEASE 超额不再能生效 |

---

## 4. 全量分布（271 条）

| 组 | 内容 | 条数 |
|---|---|---|
| 1–10 | 六事件 / 幂等 / 拒绝分类 / TRANSFER / UNKNOWN / seq / 顺序 / C1a–C14 / 随机 / 重建 | 65 |
| 11–20 | 023 + 025 各组 | 57 |
| 21–24 | 026 归属·池级·一致 + 027 RECONCILE | 90 |
| **25** | **028 三类失败路径** | **52** |
| 附 | 16.x / 22.x 改写 | 7 |

---

## 5. 复现

```powershell
cd <仓库根>
python tests\test_ledger.py    # 271 条，失败 0
python tests\run_tests.py      # 50 条，失败 0
```
