# HARA 协议修订记录 022

> 日期：2026-11-29
> 范围：§8.3 / §8.4.2 一致性修正、O1–O5 标注为局部展示、**Resource Ledger 第一阶段实现**
> 性质：文档修正 + **首次允许代码实现**（严格限定在独立 Ledger 模块）

---

## 0. 一句话

补完 021 的两处文档不一致，并把 Ledger 从设计变成**可运行的独立模块**：65 条独立测试、C1a–C14 全实现、11 条负控制；原有 50 条测试与 32 场景回归全绿。

---

## 1. 文档修正（先做，避免实现照错的规则写）

| # | 问题 | 修正 |
|---|---|---|
| 1 | §8.4.2 规则 4 写"重建**只按 `ledger_seq` 排序**"，与 §8.3「不排序」冲突 | 改为「按原始追加顺序逐位校验 `seq == i+1`，再按同序派生；**禁止排序**」，并注明是 021 的更正 |
| 2 | O1–O5 是截取片段，容易被误读为"完整日志" | 标题加「（局部展示）」，并在 §8.4.3 开头声明：真实测试必须提供**完整事件序列**，**不允许用截取片段绕过 C14** |

---

## 2. 实现范围（严格按指令）

| 项 | 实现 |
|---|---|
| 模块 | 新增 `hara_sim/ledger.py`，**不 import 任何 hara_sim 其它模块**（可独立测试） |
| 事件 | RESERVE / CONSUME / RELEASE / TRANSFER / MARK_UNKNOWN / RECONCILE（+ REJECTED） |
| 资源 | `cpu`、`bus`，**仅消耗型** |
| 占用型 | `ram` / `slot` **未实现** |
| 接入 | **未接入 Executor**；`run.py` 未 import 它 → **不存在两本账同时记账** |
| 依赖 | 零新增 |

---

## 3. 实现要点

### 3.1 `ledger_seq` 的原子分配

```python
def _append(self, **kw):
    if self._fail_next_append: ... raise LedgerError   # 注入点
    seq = self._next_seq        # ① 只读
    e = Event(ledger_seq=seq, event_id=f"ev-{n}", **kw)
    self._log.append(e)         # ② 追加
    self._next_seq += 1         # ③ 成功后才自增
```

失败 → seq 不推进、日志不增长（测试 6.1–6.3 验证）。REJECTED 同样走这条路径，因此**也占一个 seq**（测试 6.5）。

### 3.2 重建：两阶段，不排序

```python
for i, e in enumerate(events):        # 阶段一：位置 == seq
    if e.ledger_seq != i + 1: return Derived(ok=False, ...)
for e in events:                      # 阶段二：按原序派生
    ...
```

O6（`[seq2, seq1]`）直接证明：若先排序再校验，损坏会被洗成合法。

### 3.3 三类拒绝的落点

| 类 | 落点 | 是否固化 |
|---|---|---|
| BUSINESS | `result_index` | ✅ |
| CONTEXT | `context_log` | ❌（换 gen 可重试） |
| ID_CONFLICT | `conflict_log` | ❌（不覆盖原结果） |

### 3.4 六桶恒等与池级守恒

```
qty == reserved_remaining + occupied_remaining + consumed_total
       + unknown_remaining + released_total + transferred_out_total
available + reserved + consumed + unknown == capacity     # 消耗型
```

---

## 4. 实现中被测试逼出来的缺陷

| # | 缺陷 | 为什么危险 | 修法 |
|---|---|---|---|
| 1 | C3a 原先用**重算**的 `available` | 等式恒成立 → **同义反复**，账本漂移永远抓不到 | 改用**存储值**；C2 同理 |

**这条只在负控制下暴露**：正常路径跑一万次也不会红。它印证了"检查器必须配负控制"这条纪律。

---

## 5. 测试结果

| 套件 | 条数 | 失败 |
|---|---|---|
| `tests/test_ledger.py`（新增） | **65** | **0** |
| `tests/run_tests.py`（原有 + 32 场景回归） | **50** | **0** |

明细见 `HARA-LEDGER-TEST-REPORT.md`。

---

## 6. 后续统一迁移所需接口（本轮只设计，不实施）

迁移时旧逻辑要接进来，需要的入口（**均已存在或已预留**）：

| 迁移对象 | 需要的接口 | 现状 |
|---|---|---|
| `BootAllocator` | `reserve(gen=0, operation_id="boot:<boot_id>:<aid>")` | ✅ 可直接调用 |
| `ResourceRegistry.request` | `reserve` + `consume` | ✅ |
| `ResourceRegistry.release` | `release(from_bucket="reserved")` | ✅ |
| `LeaseManager.transfer` | `transfer`（替代"只加不减"） | ✅ |
| `LeaseManager.expire` | `release(reason=expired)` | ⚠️ 需在 `release` 增加 `reason` 形参 |
| 风险评估读取额度 | `derived.pool[(res,pool)]["available"]` | ✅ |

**唯一缺口**：`release()` 目前没有 `reason` 参数（到期回收需要区分来源）。列为下一步待办，不在本轮改。

---

## 7. 尚未实现的能力（明确声明）

| 项 | 状态 |
|---|---|
| 占用型资源（ram / slot）及其 `occupied` 桶路径 | 未实现 |
| 接入 Executor（执行前查额度） | 未接入 |
| BootAllocator / ResourceRegistry / LeaseManager 迁移 | 未迁移 |
| 持久化 / 跨进程恢复 | 无 |
| Fencing / Resilience | 未触碰 |
| `release(reason=...)` 形参 | 缺，见 §6 |

---

## 8. 变更文件

| 文件 | 类型 |
|---|---|
| `hara_sim/ledger.py` | 新增（实现） |
| `tests/test_ledger.py` | 新增（测试） |
| `docs/specs/resource-ledger-spec.md` | 修改（§8.4.2 排序表述、O1–O5 局部展示声明） |
| `docs/specs/protocol-revision-022.md` | 新增（本文件） |
| `docs/specs/ledger-test-report.md` | 新增（测试报告） |
| `docs/packages/022-20261129.md` | 新增（提交包） |
| `docs/README.md` | 修改（索引） |

**未修改**：`modules.py`、`agents.py`、`risk.py`、`runtime.py`、`run.py`、`scenarios/**`、`features.json`、任何依赖文件。

---

## 9. 验收自查

| 验收点 | 结果 |
|---|---|
| 六种事件正常路径 | ✅ 9 条 |
| 重复请求与异指纹冲突 | ✅ 7 条 |
| BUSINESS / CONTEXT / ID_CONFLICT 分类 | ✅ 7 条 |
| TRANSFER 双侧原子性 | ✅ 6 条（池 reserved/available 不变） |
| UNKNOWN 与 RECONCILE | ✅ 5 条 |
| 追加失败与 seq 连续性 | ✅ 6 条 |
| O1–O6 原始顺序 | ✅ 6 条（O6 证明不能排序） |
| C1a–C14 正常与负控制 | ✅ 12 条（11 条负控制全红） |
| 随机事件守恒 | ✅ 240 步，48 预留，等式成立 |
| 重建前后一致 | ✅ 4 条 |
| 未接入 Executor / 未迁移旧逻辑 | ✅ `run.py` 无 import |
| 未新增依赖 | ✅ |
| 原有测试与场景回归 | ✅ 50 条失败 0 |
