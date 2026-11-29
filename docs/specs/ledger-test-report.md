# Resource Ledger 第一阶段实现 · 测试报告

> 日期：2026-11-29
> 被测：`hara_sim/ledger.py`（新增，独立模块）
> 测试：`tests/test_ledger.py`（新增，65 条）
> 判定方式：每条都有**预期 vs 实际**，不以"没抛异常"为通过标准

---

## 0. 结果总览

| 项 | 结果 |
|---|---|
| 新增 ledger 测试 | **65 条，失败 0** |
| 原有测试 + 32 场景 | **50 条，失败 0**（回归通过） |
| 源码改动面 | 仅新增 `hara_sim/ledger.py`；未改 `modules.py` / `agents.py` / `risk.py` / `runtime.py` / `run.py` |
| 依赖 | 零新增（只用标准库 `hashlib` / `dataclasses` / `random`） |

---

## 1. 实现了什么

| 项 | 状态 |
|---|---|
| 事件类型 | RESERVE / CONSUME / RELEASE / TRANSFER / MARK_UNKNOWN / RECONCILE（+ REJECTED 审计记录） |
| 资源范围 | `cpu`、`bus`，均为**消耗型** |
| 占用型（ram / slot） | **未实现**（`RESOURCE_CLASS` 里没有） |
| `ledger_seq` | ✅ 由账本生成，追加成功后自增（原子） |
| `operation_id` 幂等 | ✅ 同 op 同指纹 → 重放；异指纹 → `ID_CONFLICT` |
| 请求指纹 | ✅ 长度前缀规范化，`kind` 进域 |
| `reservation_id` / `unknown_batch_id` / `target_reservation_id` | ✅ 账本生成，随首次响应返回，重试返回同一个 |
| 四类日志 | ✅ `result_index` / `context_log` / `conflict_log` / `anomalies` |
| 六桶模型 | ✅ `reserved / occupied / consumed / unknown / released / transferred_out` |
| 事件重建 | ✅ `rebuild()`：先按原始顺序逐位校验 seq，再按同序派生，**不排序** |
| C1a–C14 | ✅ 全部实现，含 11 条负控制 |
| 全局守恒 / 逐预留恒等 | ✅ 池级等式 + `qty == Σ六桶` |

---

## 2. 逐组测试结果

### 2.1 六类事件正常路径（9 条）

| 步 | 操作 | 结果 |
|---|---|---|
| 1 | RESERVE 5 | `reserved=5, avail=75` |
| 2–3 | CONSUME 2、1 | 六桶 `(3,0,2,0,0,0)` → `(2,0,3,0,0,0)`；`held` 不变 |
| 4 | RELEASE 2 (reserved) | `(0,0,3,0,2,0)`，状态 `EXHAUSTED` |
| 5–6 | RESERVE 5 → TRANSFER 3 | 源 `(2,0,0,0,0,3)`，目标 `(3,0,0,0,0,0)` |
| 7 | MARK_UNKNOWN 2 | 源 `(0,0,0,2,0,3)` |
| 8 | RECONCILE uq=2 cq=1 | `(0,0,1,0,1,3)` |
| 9 | C1a–C14 | 全 PASS |

### 2.2 幂等（7 条）

| # | 输入 | 预期 | 实际 |
|---|---|---|---|
| 2.1 | 同 op 同参数重放 | 重放，日志不增长 | ✅ |
| 2.3 | 同 op 异参数 | `ID_CONFLICT` | ✅ |
| 2.4–2.5 | 冲突记录 | 进 `conflict_log`，**不覆盖**首次 APPLIED | ✅ |
| 2.6 | 两次**不同 op** 的消费 | `consumed=3`（不得误去重） | ✅ |

### 2.3 三类拒绝（7 条）

| 类 | 构造 | 结果 |
|---|---|---|
| BUSINESS | `RESERVE 999`（超额） | `insufficient`，进 `result_index` |
| CONTEXT | `gen=3` 而当前 `gen=5` | `stale_gen`，进 `context_log`，**不进索引** |
| CONTEXT 后重试 | 同 op `gen=5` | **正常 APPLIED**（未被锁死） |
| ID_CONFLICT | 同 op 异参数 | 独立分类，进 `conflict_log` |

### 2.4 TRANSFER 双侧原子（6 条）

| # | 检查 | 结果 |
|---|---|---|
| 4.1–4.2 | 池 `reserved` / `available` 转移前后**不变** | ✅ |
| 4.3 | 目标 `parent_reservation_id` 指回源 | ✅ |
| 4.4 | 重试不新建目标，日志不增长 | ✅ |
| 4.5 | 目标数量未翻倍 | ✅ |

### 2.5 UNKNOWN / RECONCILE（5 条）

| # | 检查 | 结果 |
|---|---|---|
| 5.1 | `uq=3, cq=2` → `(0,0,4,0,1,0)` | ✅ |
| 5.2 | 同批次二次对账 → BUSINESS 拒绝 | ✅ |
| 5.3 | 批次只被对账一次 | ✅ |
| 5.4 | `RELEASE(from=unknown)` 被拒 | ✅ |

### 2.6 追加失败与 seq 连续性（6 条）

| # | 检查 | 结果 |
|---|---|---|
| 6.1 | 注入失败 → 抛 `LedgerError` | ✅ |
| 6.2–6.3 | `next_seq` 未推进、日志未增长 | ✅ |
| 6.4 | 之后 seq 仍为 `1..N` 连续 | ✅ |
| 6.5 | REJECTED 事件同样占 seq | ✅ |

### 2.7 顺序案例 O1–O6（6 条）

| # | 构造 | 结果 |
|---|---|---|
| O1 | 同 `at_us`：CONTEXT → APPLIED | APPLIED 生效 + `context_log=1` |
| O2 | 同 `at_us`：APPLIED → 重复 | `consumed=2` + `duplicate_replay` |
| O3 | 同 `at_us`：APPLIED → ID_CONFLICT | 首次 APPLIED 未被覆盖 |
| O4 | `seq` 重复 | **拒绝派生**（ok=False） |
| O5 | `seq` 缺口 | **拒绝派生** |
| O6 | 原始顺序 `[seq2, seq1]` | **拒绝派生**（排序会掩盖，故不排序） |

### 2.8 C1a–C14（12 条：1 正常 + 11 负控制）

| 检查器 | 负控制构造 | 结果 |
|---|---|---|
| C1a / C3a | 存储 `consumed=999` | 双双报红 ✅ |
| C2 | 存储 `available=-5` | 报红 ✅ |
| C3c | 某预留 `consumed_total += 1` | 报红 ✅ |
| C4 | 删除 creation 记录 | 报红 ✅ |
| C5a | `gen=2` 消费 `created_gen=3` 的预留 | 报红 ✅ |
| C6 | `class=CONTEXT` 但 `reason=insufficient` | 报红 ✅ |
| C7 | 两条事件同 `event_id` | 报红 ✅ |
| C9 | 转移目标 `qty` 被改成 99 | 报红 ✅ |
| C10 | 同批次两次 RECONCILE | 报红 ✅ |
| C12 | `RELEASE(from=unknown)` | 报红 ✅ |
| C14 | `seq=2` 出现在位置 0 | 报红 ✅ |
| C8 / C13 | 结构性不可违反（状态由桶派生、RELEASE 不接受 unknown） | 保留检查，正常时 PASS |

### 2.9 随机守恒（3 条）

240 步随机事件（reserve/consume/release/transfer/mark_unknown/reconcile 混合）：

| # | 检查 | 结果 |
|---|---|---|
| 9.1 | 每 20 步抽查 C1a–C14 | 全 ok |
| 9.2 | 48 个预留的 `qty == Σ六桶` | 全部成立 |
| 9.3 | 池级等式 `avail=0 + reserved=19 + consumed=59 + unknown=2 = 80` | ✅ |

### 2.10 重建一致性（4 条）

| # | 检查 | 结果 |
|---|---|---|
| 10.1 | 重建后池级一致 | ✅ |
| 10.2 | 重建后逐预留六桶一致 | ✅ |
| 10.3 | 重建后 `result_index` 一致 | ✅ |
| 10.4 | 重建结果同样通过全部检查器 | ✅ |

---

## 3. 本轮发现并修掉的实现缺陷

| # | 缺陷 | 后果 | 修法 |
|---|---|---|---|
| 1 | C3a 用**重算**的 available 做等式 | 等式恒成立 → 检查器是**同义反复**，永远抓不到账本漂移 | 改用**存储值**；C2 同理 |

这条是负控制测试逼出来的——如果只跑正常路径，C3a 会一直"通过"。

---

## 4. 未实现 / 明确不做

| 项 | 状态 |
|---|---|
| 占用型（`ram` / `slot`） | **未实现**；`RESOURCE_CLASS` 只有 cpu/bus |
| 占用型的 `occupied` 桶 | 数据结构保留，但没有事件路径会写它 |
| 接入 Executor | **未接入**（指令要求本轮不接） |
| BootAllocator / ResourceRegistry / LeaseManager 迁移 | **未迁移**；旧逻辑仍在跑，新账本不参与运行期记账 |
| 持久化 / 跨进程恢复 | 无 |
| Fencing / Resilience | 未触碰 |
| 跨资源类型的 transfer | 仅支持同类型（消耗型内部） |

**新旧账本并存说明**：本轮新增的 `ledger.py` **不参与**任何现有仿真路径（`run.py` 未 import 它），因此不存在"两本账同时记账"的问题。

---

## 5. 复现

```powershell
cd 'C:\Users\xiaox\Desktop\dsh\05-项目\小车\hara-sim'
python tests\test_ledger.py     # 65 条，失败 0
python tests\run_tests.py       # 50 条，失败 0（含 32 场景回归）
```
