# Ledger 测试报告（026 修复后）

> 日期：2026-11-29
> 被测：`hara_sim/ledger.py`（026 修订）
> 测试：`tests/test_ledger.py` · **173 条 / 失败 0**
> 回归：`tests/run_tests.py` · **50 条 / 失败 0**（含 32 场景）

---

## 1. 本轮新增（51 条）

### 组 21 · 归属校验（35 + 2 条）

每条错配用例检查 5 项：anomaly 存在 / 不入 `result_index` / 入 `not_applied` / **零部分副作用** / 检查器未被污染。

| # | 构造 | 结果 |
|---|---|---|
| 21.1 | CONSUME `aid=B` | 5/5 PASS |
| 21.2 | CONSUME `pool=safety` | 5/5 PASS |
| 21.3 | CONSUME `resource=bus` | 5/5 PASS |
| 21.4 | RELEASE `aid=B` | 5/5 PASS |
| 21.5 | TRANSFER 源 `aid=B` | 5/5 PASS |
| 21.6 | MARK_UNKNOWN `aid=B` | 5/5 PASS |
| 21.7 | RECONCILE `aid=B` | 5/5 PASS |
| 21.8 | 正控制：归属正确的 CONSUME | APPLIED，六桶 `(4,0,1,0,0,0)` |
| 21.9 | 正控制：归属正确的 RELEASE | APPLIED，六桶 `(4,0,0,0,1,0)` |

**"零部分副作用"的判定方法**：把「含坏事件的日志」与「删掉该事件的日志」分别 `fold`，比较 5 个可观察面——预留六桶、四个池字段、批次表、溯源表长度、`result_index`——必须**完全相同**。

### 组 22 · 池级负值（10 条）

| # | 检查 | 结果 |
|---|---|---|
| 22.1 | 构造出 `reserved = -5` | ✅ |
| 22.2 | C1a 抓不到 | ✅（PASS，符合预期） |
| 22.3 | C2 抓不到（语义仅限 available） | ✅（PASS，符合预期） |
| 22.4 | C3a 抓不到（总量守恒成立） | ✅（PASS，符合预期） |
| 22.5 | **C2b 必须 FAIL** | ✅ |
| 22.6 ×4 | `available` / `reserved` / `consumed` / `unknown` 分别置 −1 | 4/4 C2b 均 FAIL |
| 22.7 | 正常账本 C2b PASS | ✅ |

### 组 23 · 实时 vs 重建（4 条）

| # | 检查 | 结果 |
|---|---|---|
| 23.1 | 实时接口拒跨 aid 消费 → `BUSINESS/not_owner` | ✅ |
| 23.2 | 同事件塞进日志 → fold 不标 APPLIED | ✅ |
| 23.3 | fold 记录 `attribution_mismatch` | ✅ |
| 23.4 | 合法路径下实时状态 == `rebuild()` 状态 | ✅ |

---

## 2. 全量分布（173 条）

| 组 | 内容 | 条数 |
|---|---|---|
| 1–2 | 六事件 / 幂等 | 16 |
| 3–5 | 三类拒绝 / TRANSFER 原子 / UNKNOWN | 18 |
| 6–8 | seq / 顺序 O1–O6 / C1a–C14 | 24 |
| 9–10 | 随机守恒 / 重建一致 | 7 |
| 11–16 | 023 代际·归属·负桶·幂等·创建ID·检查器 | 36 |
| 17–20 | 025 虚假APPLIED·来源·拒绝gen·C6三类 | 21 |
| **21–23** | **026 归属·池级负值·实时一致** | **51** |

---

## 3. 回归

```
$ python tests\run_tests.py
共 50 条，失败 0 条
```

32 个场景：27 PARTIAL / 5 FAIL（负控制场景，设计如此）。

---

## 4. 本轮逼出来的事实

| # | 事实 | 怎么发现 |
|---|---|---|
| 1 | 实时接口拒的事件，重建造样接受 | 定向审计 + 21.x |
| 2 | C1a/C2/C3a 三者都抓不到 `reserved=-5` 的守恒式非法 | 22.2–22.5 构造后发现三绿一红 |
| 3 | 目标预留的 resource/pool 原先取自事件自称值 | 修归属校验时发现 TRANSFER 分支仍用 `e.resource` |

---

## 5. 复现

```powershell
cd <仓库根>
python tests\test_ledger.py    # 173 条，失败 0
python tests\run_tests.py      # 50 条，失败 0
```
