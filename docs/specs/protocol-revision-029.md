# HARA 协议修订记录 029

> 日期：2026-11-29
> 基线：`c9a2a0a9a11a2b8445142a785d8acf65bb460f0e`（028 冻结版本）
> 范围：`_apply()` 对**未知事件类型**的处理顺序
> 性质：实现修订（源码 + 测试 + 文档）。未接入 Executor，未推进 Fencing。

---

## 0. 一句话

028 给四类已知操作装了前置闸门，但**未知 kind** 走的是另一条路：先写 `events_by_res`，落到 `if/elif` 链末尾才被 `else` 拒绝。于是"失败事件"留下了"有效溯源"。

---

## 1. 问题（027/028 版本的实际顺序）

```python
r = d.reservations[rid]                # ① 预留存在
# 归属校验
if e.kind in (4 类): bad = _op_precheck(...)   # ② 四类有闸门
d.events_by_res[rid].append(e)         # ③ 未知 kind 也写进来了
...
else:                                   # ④ 直到这里才发现
    d.anomalies.append(("unknown_kind", ...))
    return False                        # ⑤ 但溯源已被污染
```

`fold()` 随后把该事件记入 `not_applied`、不写 `result_index`——**看起来失败得很干净**，实则 `events_by_res` 多了一条本不该存在的记录。而 `events_by_res` 是 C4 用来校验 origin 继承与转移链的**有效业务溯源**，不是失败审计日志。

---

## 2. 修法：类型合法性是第一道校验

```python
APPLICABLE_KINDS = frozenset({
    KIND_RESERVE, KIND_CONSUME, KIND_RELEASE,
    KIND_TRANSFER, KIND_UNKNOWN, KIND_RECONCILE,
})

def _apply(d, e) -> bool:
    if e.kind not in APPLICABLE_KINDS:          # 在任何查找与写入之前
        d.anomalies.append(("unknown_kind", e.event_id, e.kind))
        return False
    ...
```

**设计选择与理由**：

| 决策 | 理由 |
|---|---|
| 白名单放在 `_apply` **最顶部**（先于预留查找） | 类型合法性不依赖任何状态；放最前面则"未知类型"永远只产生 `unknown_kind` 一种 anomaly，不会因"预留不存在"而变成另一种 |
| `REJECTED` **不在白名单** | 它由 `fold()` 的拒绝分支处理，从不进入 `_apply`；放进白名单反而会让它落到 `else` 分支被误判 |
| 保留 `if/elif` 链末尾的 `else: unknown_kind` | 防御性残留：若未来把某个 kind 加进白名单却忘了写分支，仍会被拒（当前不可达，已在测试中标注"类型校验优先"） |
| 不改变 `_op_precheck` 与 028 的闸门顺序 | 你要求"不得绕过、删除或弱化既有校验"；028 的四类校验原样保留在类型校验之后 |

### 2.1 优先级（已文档化并由测试固定）

```
类型合法性  →  预留存在性  →  归属(aid/resource/pool)  →  操作级前置校验(028/027)  →  应用
```

测试 26.10 / 26.11 把这条顺序钉住：未知类型 + 归属错误 → 只有 `unknown_kind`；未知类型 + 预留不存在 → 只有 `unknown_kind`。

---

## 3. 失败副作用边界

| 数据 | 未知类型事件后 |
|---|---|
| `reservations` / `creation` / `batches` | 不变 |
| 六桶 | 不变 |
| 池四个余额字段 | 不变 |
| `events_by_res`（**内容**，非长度） | 不变 |
| `result_index` | 不变 |
| `Derived.ok` | 保持原有语义（顺序完好即 True） |
| `anomalies` / `not_applied` | **允许变化**（这是审计记录） |

---

## 4. 新增测试（组 26，17 条）

全部**直接构造 `Event` 调 `fold()`**，不经过实时 API。

| # | 断言 | 结果 |
|---|---|---|
| 26.1 | `Derived.ok` 语义不变（True） | ✅ |
| 26.2 | 未知类型不在 `result_index` | ✅ |
| 26.3 | 进 `not_applied` | ✅ |
| 26.4 | anomalies 含 `unknown_kind` | ✅ |
| 26.5 | **全状态快照不变**（六桶/池/预留/creation/batches/溯源内容/索引） | ✅ |
| 26.6 | `events_by_res` **逐条事件 ID 相同** | ✅ |
| 26.7 | 合法 RESERVE 的有效溯源仍在（仅 1 条，op=R） | ✅ |
| 26.8 | 六桶不变 `(5,0,0,0,0,0)` | ✅ |
| 26.9 | 池余额完全一致 | ✅ |
| 26.10 | 未知类型 + 归属错误 → 仅 `unknown_kind` | ✅ |
| 26.11 | 未知类型 + 预留不存在 → 仅 `unknown_kind` | ✅ |
| 26.12 | 六类合法事件全部 APPLIED | ✅ |
| 26.13 | 源预留溯源含全部六条 | ✅ |
| 26.14 | 目标预留溯源含 TRANSFER | ✅ |
| 26.15 | 合法链 `not_applied` 为空 | ✅ |
| 26.16 | 合法链后 C1a–C14 全通过 | ✅ |
| 26.17 | 合法链六桶 `(1,0,2,0,1,2)` | ✅ |

---

## 5. 测试结果

| 套件 | 条数 | 失败 |
|---|---|---|
| `tests/test_ledger.py` | **288**（028 的 271 + 组 26 的 17） | **0** |
| `tests/run_tests.py` | **50** | **0** |
| 32 场景 | 27 PARTIAL / 5 FAIL（负控制，预期） | — |

028 / 027 / 026 / 025 / 023 的全部既有测试**未删除、未跳过、未弱化**，本轮未改动任何旧断言。

---

## 6. 未改动

| 项 | 状态 |
|---|---|
| 028 的四类前置闸门 | 原样，未绕过 |
| 027 RECONCILE 八项 | 原样 |
| 026 归属校验 / C2b | 原样 |
| 幂等 / 三类拒绝 / 六桶 / C1a–C14 | 未改 |
| 规范 `resource-ledger-spec.md` | 未修改（无新增 checker） |
| D41 / D42 | 未裁决、未修改 |
| `fold()` 的 REJECTED 分支 | 未改 |

---

## 7. 范围外发现（只记录，未修改）

| # | 观察 | 说明 |
|---|---|---|
| 1 | `_apply` 末尾 `else: unknown_kind` 现在不可达 | 保留为防御；若未来扩充白名单需同步加分派 |
| 2 | CONSUME 在 fold 层仍无"不超 reserved"校验 | 现有实现允许重建时把 `reserved_remaining` 减成负数，由 C3d/C2b 事后捕获；是否要在前置拒绝，属规范未决，本轮不动 |

---

## 8. 变更文件

| 文件 | 类型 |
|---|---|
| `hara_sim/ledger.py` | 修改（新增 `APPLICABLE_KINDS`、`_apply` 顶部类型校验） |
| `tests/test_ledger.py` | 修改（新增组 26，17 条） |
| `docs/specs/protocol-revision-029.md` | 新增 |
| `docs/specs/ledger-test-report-029.md` | 新增 |
| `docs/README.md` | 修改（索引） |

**未修改**：`modules.py`、`agents.py`、`risk.py`、`runtime.py`、`run.py`、`scenarios/**`、`features.json`、依赖、规范文件。
