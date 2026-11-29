# HARA 协议修订记录 026

> 日期：2026-11-29
> 基线：`78654ce243a53007efc380ee0efde86cdd9f615f`（025 冻结版本）
> 范围：025 定向补充审计确认的两处问题
> 性质：实现修订（源码 + 测试 + 规范）。**未接入 Executor，未推进 Fencing。**

---

## 0. 一句话

025 把归属校验只做在**实时入口**（`_guard`），`_apply()` 重建时却直接用事件自带的 `resource`/`pool` 去改池账本——**同一条日志，实时拒、重建却接受**。026 把校验前移到重建路径，并补上池级四字段的非负检查（新 C2b，不动 C2 语义）。

---

## 1. P0-1：重建路径的归属校验

### 1.1 问题

`_apply()` 原逻辑：

```python
r = d.reservations[rid]
d.events_by_res.setdefault(rid, []).append(e)   # 先记溯源
p = d.pool[(e.resource, e.pool)]                # 再用**事件自称**的池
```

后果：

| 构造 | 结果 |
|---|---|
| `RESERVE(aid=A, cpu/normal)` 后跟 `CONSUME(aid=B)` | 实时接口拒；但该事件若已在日志里，重建会**接受并记 APPLIED** |
| 同上，`pool=safety` | 池账本被记到 safety，normal 不扣减 → **两池同时错** |
| 同上，`resource=bus` | bus 池被凭空扣减 |

### 1.2 修法

在**任何状态变更之前**（含 `events_by_res` 记录、池更新、批次创建、TRANSFER 目标创建）：

```python
if e.aid != r.aid or e.resource != r.resource or e.pool != r.pool:
    d.anomalies.append(("attribution_mismatch", e.event_id,
                        ("aid", e.aid, r.aid),
                        ("resource", e.resource, r.resource),
                        ("pool", e.pool, r.pool)))
    return False
```

`return False` 使 `fold()` 将其记入 `not_applied` 且**不写 APPLIED**（025 已建立的机制）。

池更新改为 `p = d.pool[(r.resource, r.pool)]`——用**预留自身**的 resource/pool，而非事件自称值。

### 1.3 TRANSFER 特别处理

| 项 | 规则 |
|---|---|
| 源 | `e.aid/resource/pool` 必须与源预留一致（同 §1.2 校验） |
| 目标 aid | 取 `e.target` |
| 目标 resource/pool | **强制继承源预留**（`r.resource` / `r.pool`），不取事件值 |
| 目标 parent / origin / created_gen | 沿用 025 规则不变 |
| 原子性 | 归属失败时**不创建**目标预留，源六桶不变，`transferred_out_total` 不变 |

### 1.4 负控制（7 类，全部直接构造 Event 列表调 `fold`）

判定口径：把"含坏事件的日志"与"去掉该事件的日志"分别 fold，**可观察状态必须完全相同**（六桶 / 四池字段 / 批次 / 溯源 / 索引）。

| # | 构造 | anomaly | not_applied | 索引 | 零副作用 |
|---|---|---|---|---|---|
| 21.1 | CONSUME aid=B | ✅ | ✅ | 无该 op | ✅ |
| 21.2 | CONSUME pool=safety | ✅ | ✅ | 无 | ✅ |
| 21.3 | CONSUME resource=bus | ✅ | ✅ | 无 | ✅ |
| 21.4 | RELEASE aid=B | ✅ | ✅ | 无 | ✅ |
| 21.5 | TRANSFER 源 aid=B | ✅ | ✅ | 无 | ✅ |
| 21.6 | MARK_UNKNOWN aid=B | ✅ | ✅ | 无 | ✅ |
| 21.7 | RECONCILE aid=B | ✅ | ✅ | 无 | ✅ |
| 21.8/21.9 | 归属正确的 CONSUME / RELEASE | — | — | APPLIED | 六桶按预期变化 |

每条另外验证：`C1a / C2 / C2b / C3a / C3c / C3d / C4` 全部保持 PASS（坏事件不得污染检查器）。

---

## 2. P0-2：池级负值检查

### 2.1 问题

C2 的规范定义是 `available ≥ 0`（spec §9 L712）。构造：

```
RESERVE(cpu/normal, 5) → RELEASE(from=reserved, 10)
⇒ reserved = -5, available = 85, consumed = 0, unknown = 0
```

- C1a：`reserved+consumed+unknown = -5 ≤ 80` → **PASS**
- C2：`available = 85 ≥ 0` → **PASS**
- C3a：`85 + (-5) + 0 + 0 = 80` → **PASS**

三检查器全绿，但 `reserved` 是负数——**账本已非法，却无人报**。

### 2.2 修法

**不改 C2 语义**（它只该管 `available`），新增独立检查器：

| 编号 | 定义 |
|---|---|
| **C2b** | 池级四个余额字段逐个非负：`available`、`reserved`、`consumed`、`unknown` |

规范已同步（spec §9 新增 C2b 行，并注明"**C2 未被改写**"）。

### 2.3 负控制

| # | 构造 | C1a | C2 | C3a | C2b |
|---|---|---|---|---|---|
| 22.1–22.5 | RELEASE 超量（reserved = −5） | PASS | PASS | PASS | **FAIL** |
| 22.6 | 四个字段分别置 −1（deepcopy 注入） | — | — | — | **FAIL**（4 条全红） |
| 22.7 | 正常账本 | PASS | PASS | PASS | PASS |

---

## 3. 实时 vs 重建一致性（新增验证）

| # | 检查 | 结果 |
|---|---|---|
| 23.1 | 实时接口拒跨 aid 消费（`BUSINESS/not_owner`） | ✅ |
| 23.2 | 同样归属错误的事件塞进日志 → fold 不标 APPLIED | ✅ |
| 23.3 | fold 记录 `attribution_mismatch` | ✅ |
| 23.4 | 合法路径下实时状态与 `rebuild()` 完全一致 | ✅ |

---

## 4. 未改动的旧行为（回归确认）

| 项 | 状态 |
|---|---|
| `operation_id` / fingerprint 幂等 | 未改，122 条旧测试全过 |
| BUSINESS / CONTEXT / ID_CONFLICT 分类 | 未改 |
| C4 / C5a / C5c / C6 / C10 / C11 | 未改 |
| 六桶恒等与非负（C3c / C3d） | 未改 |
| TRANSFER 原子性与累计转移（C9） | 未改，目标改为继承源 resource/pool（不改变合法路径行为） |
| `ledger_seq` 原始追加顺序（C14） | 未改，fold 仍不排序 |
| `_apply()` 失败不入 APPLIED | 026 扩大适用面（归属失败也走该路径） |
| **D41**（`not_applied` 是否参与幂等） | **未裁决、未修改** |
| **D42**（无主事件是否升级致命） | **未裁决、未修改** |

---

## 5. 测试结果

| 套件 | 条数 | 失败 |
|---|---|---|
| `tests/test_ledger.py` | **173**（原 122 + 新增 51） | **0** |
| `tests/run_tests.py` | **50** | **0** |
| 32 场景 | 27 PARTIAL / 5 FAIL（负控制，预期） | — |

新增 51 条分布：归属 7×5 = 35、正控制 2、池级 10、实时/重建一致 4。

---

## 6. 变更文件

| 文件 | 类型 |
|---|---|
| `hara_sim/ledger.py` | 修改（`_apply` 归属前置、TRANSFER 目标继承、新增 C2b） |
| `tests/test_ledger.py` | 修改（新增 3 组 51 条） |
| `docs/specs/resource-ledger-spec.md` | 修改（§9 新增 C2b 行、头部版本标注） |
| `docs/specs/protocol-revision-026.md` | 新增 |
| `docs/specs/ledger-test-report-026.md` | 新增 |
| `docs/README.md` | 修改（索引） |

**未修改**：`modules.py`、`agents.py`、`risk.py`、`runtime.py`、`run.py`、`scenarios/**`、`features.json`、依赖。
