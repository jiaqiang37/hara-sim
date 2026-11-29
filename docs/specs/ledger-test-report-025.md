# Ledger 测试报告（025 修复后）

> 日期：2026-11-29
> 被测：`hara_sim/ledger.py`（025 修订）
> 测试：`tests/test_ledger.py` · **122 条 / 失败 0**
> 回归：`tests/run_tests.py` · **50 条 / 失败 0**（含 32 场景）

---

## 1. 本轮新增（21 条）逐条结果

### P0 重建不得虚假 APPLIED（9 条）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 17.1 | 两条 RESERVE 同 `reservation_id` | 第二个 op 无结果 | `result_index` 只有 R1 ✅ |
| 17.2 | 同上 | 进 `not_applied` | `['R2']` ✅ |
| 17.3 | 同上 | 首个预留 `qty=2` 未被覆盖 | 2 ✅ |
| 17.4 | 同上 | `reserved=2`（未应用不产生资源） | 2 ✅ |
| 17.5 | 两条 MARK_UNKNOWN 同 `unknown_batch_id` | 第二个 op 无结果 | ✅ |
| 17.6 | 同上 | `unknown=2`（只生效一次） | ✅ |
| 17.7 | CONSUME 指向不存在预留 | 不应用 + 进 `not_applied` | ✅ |
| 17.8 | 正常 RESERVE（防过度收紧） | 仍 `APPLIED` | ✅ |
| 17.9 | 正常路径 | `not_applied == []` | ✅ |

### C4 来源继承（4 条）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 18.1 | 后续事件 `origin=None` | C4 红 | ✅ |
| 18.2 | `origin` 指向其他请求 | C4 红 | ✅ |
| 18.3 | `target_origin` ≠ TRANSFER 的 op | C4 红 | ✅ |
| 18.4 | 正常转移 | C4 不误报 | ✅ |

### REJECTED 原始 gen（3 条）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 19.1 | `current=5`，请求 `gen=2` | 记录 `gen=2` | ✅ |
| 19.2 | 操作 `gen=4` 于 `created_gen=5` | 记录 `gen=4` | ✅ |
| 19.3 | 同上 | 记录值 ≠ `current_gen`(3) | ✅ |

### C6 三类全覆盖（5 条）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 20.1 | BUSINESS 日志 + reason=`stale_gen` | C6 红 | ✅ |
| 20.2 | CONTEXT 日志 + reason=`insufficient` | C6 红 | ✅ |
| 20.3 | ID_CONFLICT 日志 + reason=`insufficient` | C6 红 | ✅ |
| 20.5 | 三类各一条合法拒绝 | C6 PASS | ✅ |
| 20.6 | 同上 | 三类日志各 1 条 | 1/1/1 ✅ |

### P2 断言修正（1 条，并入原 14 组）

| # | 旧断言 | 新断言 |
|---|---|---|
| 14.1 | `r.get("class") is None or True`（恒真） | `ok is False ∧ class==CONTEXT ∧ reason=="stale_gen"` |

---

## 2. 全量分布（122 条）

| 组 | 内容 | 条数 |
|---|---|---|
| 1 | 六类事件正常路径 | 9 |
| 2 | 幂等 | 7 |
| 3 | 三类拒绝 | 7 |
| 4 | TRANSFER 原子 | 6 |
| 5 | UNKNOWN/RECONCILE | 5 |
| 6 | 追加失败与 seq | 6 |
| 7 | 顺序 O1–O6 | 6 |
| 8 | C1a–C14 正常/负控制 | 12 |
| 9 | 随机守恒 | 3 |
| 10 | 重建一致 | 4 |
| 11 | 代际实时拒绝 | 9 |
| 12 | 归属校验 | 6 |
| 13 | 六桶非负 | 3 |
| 14 | CONTEXT 幂等 | 5 |
| 15 | 创建 ID 唯一 | 5 |
| 16 | 检查器补强 | 8 |
| **17** | **重建不得虚假 APPLIED** | **9** |
| **18** | **C4 来源继承** | **4** |
| **19** | **REJECTED 原始 gen** | **3** |
| **20** | **C6 三类覆盖** | **5** |
| | **合计（运行时，含循环展开）** | **122** |

---

## 3. 回归

```
$ python tests\run_tests.py
共 50 条，失败 0 条
```

5 个负控制场景仍按预期 FAIL；`legacy_expectation` 未删改。

---

## 4. 本轮发现并修掉的实现缺陷

| # | 缺陷 | 怎么发现的 |
|---|---|---|
| 1 | `_apply` 提前 `return` 后仍被标 `APPLIED` | GPT 审计 + 17.x 负控制 |
| 2 | C4 允许 `origin=None` | 18.1 负控制 |
| 3 | 目标 origin 只做"两边相等"，自证通过 | **18.3 首次跑时没红**，改为锚定 `operation_id` |
| 4 | `RELEASE` 非法来源仍记 APPLIED | 自查 `_apply` 返回路径时发现，补 `return False` |

---

## 5. 复现

```powershell
cd 'C:\Users\xiaox\Desktop\dsh\05-项目\小车\hara-sim'
python tests\test_ledger.py    # 122 条，失败 0
python tests\run_tests.py      # 50 条，失败 0
```
