# Ledger 第一阶段测试报告（023 修复后）

> 日期：2026-11-29
> 被测：`hara_sim/ledger.py`（023 修订）
> 测试：`tests/test_ledger.py` · **101 条 / 失败 0**
> 回归：`tests/run_tests.py` · **50 条 / 失败 0**（含 32 场景）
> 判定标准：每条都给预期 vs 实际，**不以"没抛异常"为通过**

---

## 0. 总览

| 组 | 覆盖内容 | 条数 |
|---|---|---|
| 1 | 六类事件正常路径 | 9 |
| 2 | 幂等（重放 / 冲突 / 独立消费） | 7 |
| 3 | 三类拒绝分类 | 7 |
| 4 | TRANSFER 双侧原子 | 6 |
| 5 | UNKNOWN / RECONCILE | 5 |
| 6 | 追加失败与 seq 连续性 | 6 |
| 7 | 顺序案例 O1–O6 | 6 |
| 8 | C1a–C14 正常 + 11 条负控制 | 12 |
| 9 | 随机守恒 240 步 | 3 |
| 10 | 重建一致性 | 4 |
| **11** | **代际实时拒绝（023 新增）** | **9** |
| **12** | **归属校验（023 新增）** | **6** |
| **13** | **六桶非负（023 新增）** | **3** |
| **14** | **CONTEXT 与幂等（023 新增）** | **5** |
| **15** | **创建 ID 唯一（023 新增）** | **5** |
| **16** | **检查器补强（023 新增）** | **8** |
| | **合计** | **101** |

---

## 1. 023 新增组的逐条结果

### 11 代际实时拒绝（9 条）

| # | 输入 | 预期 | 实际 |
|---|---|---|---|
| 11.1 | `RESERVE(gen=5)`，`current_gen=3` | `created_gen=5` | 5 ✅ |
| 11.2 | `CONSUME(gen=4)` 该预留 | `CONTEXT/gen_too_old_for_reservation` | 一致 ✅ |
| 11.3 | 上一次拒绝后 | 六桶仍 `(5,0,0,0,0,0)` | 一致 ✅ |
| 11.4 | `RELEASE(gen=4)` | 同上拒绝 | 一致 ✅ |
| 11.5 | `TRANSFER(gen=4)` | 同上拒绝 | 一致 ✅ |
| 11.6 | `MARK_UNKNOWN(gen=4)` | 同上拒绝 | 一致 ✅ |
| 11.7 | `RECONCILE(gen=4)` | 同上拒绝 | 一致 ✅ |
| 11.8 | `set_gen(2)`（回退） | 抛 `LedgerError` | 抛出 ✅ |
| 11.9 | 回退失败后 | `current_gen` 仍为 3 | 一致 ✅ |

### 12 归属校验（6 条）

| # | 构造 | 预期原因 | 实际 |
|---|---|---|---|
| 12.1 | `aid="B"` 消费 A 的预留 | `not_owner` | 一致 ✅ |
| 12.2 | `resource="bus"` 消费 cpu 预留 | `resource_mismatch` | 一致 ✅ |
| 12.3 | `pool="safety"` 消费 normal 预留 | `pool_mismatch` | 一致 ✅ |
| 12.4 | `reservation_id="res-999"` | `reservation_not_found` | 一致 ✅ |
| 12.5 | 四次误用之后 | 目标预留六桶不变 | 一致 ✅ |
| 12.6 | 同上 | bus / safety 池 `reserved` 仍为 0 | 一致 ✅ |

### 13 六桶非负（3 条）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 13.1 | 正常账本 | C3c 与 C3d 均 PASS | 一致 ✅ |
| 13.2 | `reserved -5 / consumed +5`（**总和不变**） | C3c 仍 PASS | 一致 ✅ |
| 13.3 | 同上 | **C3d 必须 FAIL** | 一致 ✅ |

### 14 CONTEXT 与幂等（5 条）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 14.1 | `gen=2` 时 `RESERVE`（current=5） | 被拒 | 一致 ✅ |
| 14.2 | 同上 | 记入 `context_fp` | 一致 ✅ |
| 14.3 | 同 op **换 qty** 重试 | `ID_CONFLICT` | 一致 ✅ |
| 14.4 | 冲突后 | 池 `reserved` 未被二次占用 | 一致 ✅ |
| 14.5 | 同 op **同 qty** 新 gen | 正常执行 | 一致 ✅ |

### 15 创建 ID 唯一（5 条）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 15.1 | 两条 RESERVE 同 `reservation_id` | `duplicate_creation_id` | 一致 ✅ |
| 15.2 | 同上 | 原预留 `qty=2` **未被覆盖** | 一致 ✅ |
| 15.3 | 同上 | C7 报红 | 一致 ✅ |
| 15.4 | 两条 MARK_UNKNOWN 同 `ubid` | `duplicate_unknown_batch_id` | 一致 ✅ |
| 15.5 | 同上 | C7 报红 | 一致 ✅ |

### 16 检查器补强（8 条）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 16.1 | `TRANSFER(qty=10)` 于 `qty=5` 的父预留 | C4 报红（转出超量） | 一致 ✅ |
| 16.2 | 同上 | C3d 报红（父桶为负） | 一致 ✅ |
| 16.3 | 目标 `created_gen` 被改成 3（TRANSFER.gen=5） | C5c 报红 | 一致 ✅ |
| 16.4 | 同批次对账两次 | C10 报红 | 一致 ✅ |
| 16.5 | 同批次对账一次 | C10 PASS | 一致 ✅ |
| 16.6 | 同 op 异指纹两条 APPLIED（损坏日志） | C11 报红 | 一致 ✅ |
| 16.7 | 正常 `ID_CONFLICT` | C11 不误报 | 一致 ✅ |
| 16.8 | 只改 `reserved` 不改 `available` | C3a 报红（漂移被抓） | 一致 ✅ |

---

## 2. 回归

```
$ python tests/run_tests.py
共 50 条，失败 0 条      （含 32 场景：5 个负控制仍按预期 FAIL）
```

原有测试与 `legacy_expectation` **未删改**。

---

## 3. 复现

```powershell
cd 'C:\Users\xiaox\Desktop\dsh\05-项目\小车\hara-sim'
python tests\test_ledger.py    # 101 条，失败 0
python tests\run_tests.py      # 50 条，失败 0
```
