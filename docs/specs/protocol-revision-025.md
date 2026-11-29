# HARA 协议修订记录 025

> 日期：2026-11-29
> 基线：commit `747c1f751e7b3c450b1c18acd93e57238626e9e5`
> 范围：GPT 第二轮源码审查提出的 5 项问题
> 性质：实现修订（源码 + 测试 + 文档）。**未接入 Executor。**

---

## 0. 一句话

`fold()` 之前**只要没抛异常就写 `APPLIED`**——重复 ID、无主事件这些"记录但不应用"的情况也被标成成功，导致 `result_index` 与真实账本不一致。025 让 `_apply()` 返回布尔，只有真正应用才写 `APPLIED`。

---

## 1. P0：重建时的虚假 APPLIED

### 1.1 问题

旧 `fold`：

```python
_apply(d, e)                                   # 内部可能提前 return，什么都没做
d.result_index[e.operation_id] = (fp, "APPLIED:…")   # 却无条件标记成功
```

`_apply` 有四个"记录异常后 return"的分支：重复 `reservation_id`、重复 `unknown_batch_id`（MARK_UNKNOWN 路径与 TRANSFER 目标路径）、事件指向不存在的预留。这些都会**错误地产生 APPLIED**。

### 1.2 修法

`_apply()` 改为 `-> bool`：

| 情况 | 返回值 | 后果 |
|---|---|---|
| 真正应用 | `True` | 写入 `APPLIED:<event_id>` |
| 重复创建 ID / 无主事件 / 非法来源 | `False` | 记 `anomalies` + `not_applied`，**不写 result_index** |

`Derived` 新增 `not_applied: list[(operation_id, event_id)]`，用于核对"哪些操作被记录了却没生效"。

### 1.3 负控制（实测）

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 17.1 | 两条 RESERVE 同 `reservation_id` | 第二个 op 不在 `result_index` | `keys=[R1]` ✅ |
| 17.2 | 同上 | 进入 `not_applied` | `['R2']` ✅ |
| 17.3 | 同上 | 首个预留 `qty` 未被覆盖 | `qty=2` ✅ |
| 17.4 | 同上 | 未应用不得产生资源 | `reserved=2` ✅ |
| 17.5 | 两条 MARK_UNKNOWN 同 `unknown_batch_id` | 第二个 op 无结果 | `keys` 无 U2 ✅ |
| 17.6 | 同上 | 只生效一次 | `unknown=2` ✅ |
| 17.7 | CONSUME 指向不存在的预留 | 不应用 | 无结果 + 进 `not_applied` ✅ |
| 17.8–17.9 | 正常路径（防过度收紧） | 仍是 APPLIED、`not_applied` 为空 | ✅ |

---

## 2. P1：C4 来源继承

### 2.1 问题

旧实现允许 `origin_request_id is None` 通过（`not in (None, r.origin…)`），等于给"没写来源"开了后门。

### 2.2 修法

| 检查 | 规则 |
|---|---|
| 后续事件继承 | `e.origin_request_id` **必须精确等于** `r.origin_request_id`（None 不再合法） |
| 转移目标 origin | `c.target_origin_request_id` **必须等于该 TRANSFER 的 `operation_id`**，且等于目标预留的 `origin_request_id` |

**为什么加第二条**：目标预留的 origin 本来就是从事件派生出来的，只校验"两边相等"会自证。必须锚定到 `operation_id` 这个独立常量。

### 2.3 负控制

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 18.1 | CONSUME 的 origin 为 `None` | C4 红 | ✅ |
| 18.2 | origin 指向别的请求 | C4 红 | ✅ |
| 18.3 | `target_origin` ≠ TRANSFER 的 op | C4 红 | ✅ |
| 18.4 | 正常转移 | C4 不误报 | ✅ |

---

## 3. P1：REJECTED 保留原始 gen

### 3.1 问题

旧 `_reject()` 写的是 `gen=self._current_gen`。于是"请求带 gen=2 被 stale_gen 拒"的记录上写着 `gen=5`（当前代际），**原始上下文丢失**，事后无法回答"当时用的是哪一代"。

### 3.2 修法

`_reject()` 增加 `gen` 参数；六个公开操作入口在首行设置 `self._req_gen = gen`，拒绝记录默认取该值。**不再用 `current_gen` 覆盖**。

### 3.3 负控制

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 19.1 | `current=5`，请求 `gen=2` → stale_gen | 记录 `gen=2` | ✅ |
| 19.2 | `created_gen=5`、`current=3`，操作 `gen=4` | 记录 `gen=4` | ✅ |
| 19.3 | 同上 | 记录值 ≠ `current_gen`(3) | ✅ |

---

## 4. P1：C6 覆盖三类拒绝

### 4.1 问题

旧 C6 只遍历 `context_log + conflict_log`，**业务拒绝完全没被检查**（它只存在于 `result_index` 的字符串里）。于是"业务拒绝的 class/reason 写错"永远不会被发现。

### 4.2 修法

`Derived` 新增 `business_log`，`fold` 在 BUSINESS 分支同时写入；C6 改为遍历 `business_log + context_log + conflict_log`。

### 4.3 负控制

| # | 构造 | 预期 | 实际 |
|---|---|---|---|
| 20.1 | BUSINESS 日志但 reason=`stale_gen` | C6 红 | ✅ |
| 20.2 | CONTEXT 日志但 reason=`insufficient` | C6 红 | ✅ |
| 20.3 | ID_CONFLICT 日志但 reason=`insufficient` | C6 红 | ✅ |
| 20.5–20.6 | 三类各一条合法拒绝 | C6 PASS，三类日志各 1 条 | ✅ |

---

## 5. P2：测试断言修正

| 位置 | 问题 | 修法 |
|---|---|---|
| 14.1 | `check("…", r.get("class") is None or True, …)` —— **恒真** | 改为断言 `ok is False ∧ class==CONTEXT ∧ reason==stale_gen` |

**全量扫描结果**：对 `or True` / `is None or` / `, True,` / `not False` 等模式做正则扫描，除 14.1 外**无其他永真断言**。

---

## 6. 测试与回归

| 套件 | 条数 | 失败 |
|---|---|---|
| `tests/test_ledger.py` | **122**（原 101 + 新增 21） | **0** |
| `tests/run_tests.py`（含 32 场景） | **50** | **0** |

新增分布：P0 重建 9 · C4 来源 4 · 拒绝 gen 3 · C6 五条 · 14.1 修正 1（并入原组）。

---

## 7. 未解决问题

| # | 项 | 说明 |
|---|---|---|
| 1 | 占用型 `ram`/`slot` | 仍未实现（`occupied` 桶无业务路径） |
| 2 | 接入 Executor | 未接入（`run.py` 不 import ledger） |
| 3 | 持久化 / 跨进程 | 无；D40 仍开放 |
| 4 | `not_applied` 未参与幂等 | 未应用的 op 不写 `result_index`，同 op 重试会被当作首次请求；是否需要"记录但不可重试"待定（D41） |
| 5 | `event_without_reservation` 属日志损坏还是可恢复 | 当前按"记异常不应用"处理，未升级为致命（D42） |

---

## 8. 变更文件

| 文件 | 类型 |
|---|---|
| `hara_sim/ledger.py` | 修改（`_apply` 返回 bool、`not_applied`、`business_log`、`_reject(gen=)`、C4 精确继承、C6 三类、`illegal_from_bucket` 不记 APPLIED） |
| `tests/test_ledger.py` | 修改（新增 21 条 + 修 14.1） |
| `docs/specs/protocol-revision-025.md` | 新增 |
| `docs/specs/ledger-test-report-025.md` | 新增 |
| `docs/packages/025-20261229.md` | 新增（提交包） |
| `docs/README.md` | 修改（索引） |

**未修改**：`modules.py`、`agents.py`、`risk.py`、`runtime.py`、`run.py`、`scenarios/**`、`features.json`、依赖。
