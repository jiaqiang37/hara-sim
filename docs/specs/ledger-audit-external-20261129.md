<!-- 外部独立审计 · 原文照录，未修改 -->
> **来源**：独立审计（Claude Opus 5.5），2026-11-29，在只读副本上完成
> **审计对象**：commit `71b6d11`（`hara_sim/ledger.py` + `tests/test_ledger.py`）
> **状态**：**所列缺陷尚未修复**；本文件仅存档审计原文，供修订与复审对照
> **已复现**：P0-1 / P1-1 / P1-3 三条由实现者独立运行确认成立
> 　（`RESERVE(gen=5)` 后 `CONSUME(gen=4)` 返回 `{'ok': True, 'consumed': 2}`；C5a 仅事后报红）
> **审计边界**：单线程、单进程、消耗型 cpu/bus；未覆盖占用型、并发、持久化


# HARA Resource Ledger 独立代码审计报告

> 审计日期：2026-11-29
> 审计对象：hara_sim/ledger.py（710 行）+ tests/test_ledger.py（502 行）
> 审计员：独立审计（Claude Opus 5.5）
> 审计标准：不预设实现正确，直接从源码和测试中发现问题

---

## 执行摘要

**总体判定：存在多个 P0 级缺陷，不允许进入生产环境**

- **发现 P0 缺陷：3 个**
- **发现 P1 缺陷：5 个**
- **发现 P2 缺陷：4 个**
- **测试覆盖问题：2 个关键场景缺失**

---

## P0 缺陷（阻断性，必须修复）

### P0-1：CONSUME 未校验代际约束（C5a 失效）

**严重程度**：P0
**源码位置**：`ledger.py:564-583`

**问题**：
```python
def consume(self, *, aid: str, resource: str, pool: str, reservation_id: str,
            qty: int, gen: int, operation_id: str, at_us: int = 0) -> dict[str, Any]:
    # ...
    r = self.derived.reservations.get(reservation_id)
    if r is None or not self._gen_ok(gen):
        reason = "over_consume" if r is None else "stale_gen"
        cls = CLS_BUSINESS if r is None else CLS_CONTEXT
        return self._reject(operation_id, fp, cls, reason, aid, resource, pool, qty, at_us)
```

**缺陷**：只检查 `gen >= current_gen`（`_gen_ok`），但**未检查 `gen >= r.created_gen`**。

**触发条件**：
1. 账本 `current_gen=5`
2. RESERVE 创建预留 `r1`，`created_gen=5`
3. 账本回退到 `current_gen=3`（或代际不单调递增的系统）
4. CONSUME 使用 `gen=3` 消费 `r1`

**最小复现**：
```python
l = Ledger(CAP, current_gen=5)
r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=5, operation_id="R1")
l.set_gen(3)  # 回退代际
result = l.consume(aid="A", resource="cpu", pool="normal", 
                   reservation_id=r["reservation_id"], qty=2, gen=3, operation_id="C1")
# 预期：CONTEXT 拒绝（旧代际不能操作新代际预留）
# 实际：成功消费
```

**预期行为**：CONTEXT 拒绝，`reason="gen_too_old_for_reservation"`

**实际行为**：成功执行，违反 C5a 约束

**修复建议**：
```python
def consume(self, ...):
    # ...
    r = self.derived.reservations.get(reservation_id)
    if r is None:
        return self._reject(operation_id, fp, CLS_BUSINESS, "over_consume", ...)
    if not self._gen_ok(gen):
        return self._reject(operation_id, fp, CLS_CONTEXT, "stale_gen", ...)
    if gen < r.created_gen:  # ← 新增
        return self._reject(operation_id, fp, CLS_CONTEXT, "gen_too_old_for_reservation", ...)
```

**负控制测试**：test_ledger.py 的 8.5 只测试了 `fold()` 路径（手工构造日志），但**未测试 `Ledger.consume()` 是否拒绝**。

---

### P0-2：RELEASE 未校验代际约束（C5a 失效）

**严重程度**：P0
**源码位置**：`ledger.py:585-608`

**问题**：与 P0-1 相同，`release()` 也只检查 `_gen_ok(gen)`，未检查 `gen >= r.created_gen`。

**触发条件**：同 P0-1

**修复建议**：在 `release()` 中也加入 `gen < r.created_gen` 检查。

---

### P0-3：MARK_UNKNOWN 未校验代际约束（C5a 失效）

**严重程度**：P0
**源码位置**：`ledger.py:636-658`

**问题**：与 P0-1/P0-2 相同。

**触发条件**：同 P0-1

**修复建议**：在 `mark_unknown()` 中加入 `gen < r.created_gen` 检查。

---

## P1 缺陷（高风险，强烈建议修复）

### P1-1：TRANSFER 源代际校验不足（C5b 只在重建时检查）

**严重程度**：P1
**源码位置**：`ledger.py:610-634`

**问题**：
```python
def transfer(self, ...):
    r = self.derived.reservations.get(reservation_id)
    if r is None or not self._gen_ok(gen):
        reason = "insufficient" if r is None else "stale_gen"
        # ...
```

只检查 `gen >= current_gen`，但**未检查 `gen >= r.created_gen`**（C5b 要求）。C5b 只在 `check_all()` 里检查（`ledger.py:413-419`），意味着**写入时不拒绝，只在重建时报红**。

**触发条件**：
1. RESERVE 创建 `r1`，`gen=5`
2. 账本 `set_gen(3)`
3. TRANSFER 使用 `gen=3` 转移 `r1` 的资源
4. 实时不拒绝，但 `rebuild()` 后 C5b 失败

**预期行为**：TRANSFER 时立即拒绝

**实际行为**：写入成功，重建时才发现矛盾

**修复建议**：在 `transfer()` 中加入 `gen < r.created_gen` 检查。

---

### P1-2：RECONCILE 未校验代际约束

**严重程度**：P1
**源码位置**：`ledger.py:660-688`

**问题**：与 P1-1 类似，只检查 `_gen_ok(gen)`，未检查 `gen >= r.created_gen`。

---

### P1-3：池级 `available` 可能为负而 C2 不报警

**严重程度**：P1
**源码位置**：`ledger.py:339-343` + `ledger.py:361-364`

**问题**：
```python
def _recompute_available(d: Derived) -> None:
    for key, p in d.pool.items():
        p["available"] = (p["capacity"] - p["reserved"] - p["consumed"]
                          - p["occupied"] - p["unknown"]) if "occupied" in p else (
            p["capacity"] - p["reserved"] - p["consumed"] - p["unknown"])
```

`_recompute_available()` 在每次 `fold()` 结束后调用，**覆盖**了 `_apply()` 中累加的 `available`。如果 `reserved + consumed + unknown > capacity`，计算出的 `available` 会是负数。

但 C2 检查器（`ledger.py:363`）读取的是**存储值** `p["available"]`，如果中间某次增量操作（如 `RESERVE`）使池超卖，`_recompute_available()` 会掩盖这个超卖：

**触发条件**（理论）：
1. 池 `capacity=80`
2. 通过某种路径使 `reserved=85`（如并发、或账本内部 bug）
3. `_recompute_available()` 算出 `available=-5`
4. C2 检查 `p["available"] < 0` → **报警**（这个能抓到）

**但真正的问题是**：C1a/C3a 用的是**累加值**，而 C2 用的是**重算值**。这两种来源不一致，容易在边界条件下漏掉增量错误。

**预期行为**：C1a/C2/C3a 应统一用同一套数据来源（要么全用累加，要么全用重算）。

**实际行为**：混用，增加审计复杂度。

**修复建议**：
1. 要么在 `_apply()` 中不写 `available`，只写 `reserved/consumed/unknown`，所有 `available` 都靠重算（当前接近这个）
2. 要么让 C2 也检查 `reserved + consumed + unknown <= capacity`（变成 C1a 的副本）

**影响**：当前实现下，C2 仍能抓到负 `available`，但逻辑不清晰。

---

### P1-4：C3a 逻辑与代码注释矛盾

**严重程度**：P1
**源码位置**：`ledger.py:366-372`

**问题**：
```python
# C3a 全局等式（用存储值；若用重算值则恒成立，等于没检查）
bad3 = []
for k, p in d.pool.items():
    lhs = p["available"] + p["reserved"] + p["consumed"] + p["unknown"]
    if lhs != p["capacity"]:
        bad3.append((k, lhs, p["capacity"]))
```

注释说"用存储值"，但 `p["available"]` 在每次 `fold()` 结束后被 `_recompute_available()` **重算覆盖**，实际上是**半重算半存储**。

根据 022 修订记录（第 4 节），这条原先是"用重算的 available"导致同义反复，现在改成"用存储值"。但当前代码中，`available` **仍然是重算的**（见 `_recompute_available()`）。

**预期行为**：要么 `available` 完全不重算（在 `_apply()` 中累加），要么注释改成"用重算值，但因 r/c/u 是累加的，仍能抓到它们的漂移"。

**实际行为**：注释与实现不符。

**修复建议**：统一语义，或将 `_recompute_available()` 改名为 `_validate_and_set_available()`，明确它是"校验 + 兜底"而非"可选重算"。

---

### P1-5：C10 检查器逻辑漏洞：同批次第三次对账无法拒绝

**严重程度**：P1
**源码位置**：`ledger.py:677-679` + `ledger.py:459-460`

**问题**：
```python
# reconcile() 中：
if b["reconciled"] >= 1:
    return self._reject(operation_id, fp, CLS_BUSINESS, "no_unknown_to_reconcile", ...)

# C10 检查器：
bad10 = [(b, v["reconciled"]) for b, v in d.batches.items() if v["reconciled"] > 1]
```

逻辑：
- `reconcile()` 拒绝 `reconciled >= 1` 的批次
- C10 只报警 `reconciled > 1` 的批次

**如果第一次对账后 `reconciled=1`，第二次会被 `reconcile()` 拒绝，`reconciled` 仍为 1**（因为拒绝不改数量）。C10 检查 `> 1`，不会报警。

**但如果有路径能绕过 `reconcile()` 的检查**（如直接写日志、或并发竞态），使 `reconciled=2`，C10 才会报警。

**触发条件**（当前实现下理论无法触发，但逻辑不严密）：
1. 批次 `ub-1` 被对账一次，`reconciled=1`
2. 通过某种方式（如日志篡改）再追加一条 `RECONCILE(ub-1)`
3. `fold()` 时 `_apply()` 中 `b["reconciled"] += 1` → `reconciled=2`
4. C10 报警

**问题**：C10 应检查 `reconciled != 0 and reconciled != 1`，而不是 `> 1`。或者改成 `>= 2`，语义更清晰（"至少对账两次"）。

**预期行为**：C10 检查 `reconciled > 1`（至少两次生效）

**实际行为**：同预期，但边界条件不清晰

**修复建议**：
```python
bad10 = [(b, v["reconciled"]) for b, v in d.batches.items() if v["reconciled"] not in (0, 1)]
```

或明确注释："reconciled 只能是 0（未对账）或 1（已对账一次），任何其他值都是异常"。

---

## P2 缺陷（中风险，建议修复）

### P2-1：`_pool_available()` 函数未被使用

**严重程度**：P2
**源码位置**：`ledger.py:347-348` + `ledger.py:535`

**问题**：
```python
def _pool_available(p: dict[str, int]) -> int:
    return p["capacity"] - p["reserved"] - p["consumed"] - p["unknown"]

# Ledger._avail() 中：
def _avail(self, resource: str, pool: str) -> int:
    return _pool_available(self.derived.pool[(resource, pool)])
```

`_pool_available()` 是模块级函数，但 `_recompute_available()` 中重复了相同逻辑，未调用它。

**影响**：代码重复，维护时可能遗忘同步修改。

**修复建议**：删除 `_pool_available()`，或让 `_recompute_available()` 调用它。

---

### P2-2：C4 未校验转移链的数量约束

**严重程度**：P2
**源码位置**：`ledger.py:380-398`

**问题**：C4 检查器第 ④ 条（规格 §4.2）要求"转移需父预留存在且转出量充足"。当前实现只检查：
```python
elif c.reservation_id not in d.reservations:
    bad4.append((rid, "parent_not_found"))
```

但**未检查** `record.qty <= 父预留当时可转出量`。

**触发条件**：
1. 源预留 `r1` 只有 `reserved_remaining=5`
2. 手工构造日志：`TRANSFER(r1, qty=10)` 创建目标 `r2`
3. `fold()` 后 `r1.reserved_remaining=-5`（负数）
4. C4 不报警（只检查父存在，不检查数量）
5. C1a/C3c 会报警（桶负数 / 恒等式破），但 C4 未尽职

**预期行为**：C4 也应检查 `sum(TRANSFER.qty where src==parent) <= parent.qty`

**实际行为**：只检查父存在

**修复建议**：
```python
# C4 中新增：
for rid, r in d.reservations.items():
    c = d.creation.get(rid)
    if c is not None and c.kind == KIND_TRANSFER:
        parent = d.reservations.get(c.reservation_id)
        if parent is not None:
            if c.qty > parent.qty:  # ← 转出量不能超过源预留总量
                bad4.append((rid, "transfer_qty_exceeds_parent"))
```

---

### P2-3：C5c 未实现

**严重程度**：P2
**源码位置**：`ledger.py:354` + `check_all()` 无 C5c

**问题**：规格 §9（检查器表格）要求 C5c："目标预留的 `created_gen = TRANSFER.gen`；其后 `CONSUME.gen >= TRANSFER.gen`"。

当前实现中，C5a 检查所有后续操作（包括对目标预留的操作），但**未单独实现 C5c** 的"目标预留的 `created_gen` 必须等于 TRANSFER.gen"。

**触发条件**：
1. 手工构造 `TRANSFER` 事件，`gen=5`，但在 `_apply()` 中创建目标预留时写 `created_gen=3`
2. C5a 只检查 "后续操作 gen >= created_gen"，不检查 "TRANSFER 目标的 created_gen == TRANSFER.gen"

**预期行为**：C5c 单独检查

**实际行为**：合并到 C5a，但语义不完整

**修复建议**：在 C5a 后增加 C5c：
```python
bad5c = []
for rid, r in d.reservations.items():
    c = d.creation.get(rid)
    if c is not None and c.kind == KIND_TRANSFER:
        if r.created_gen != c.gen:
            bad5c.append((rid, r.created_gen, c.gen))
out.append(("C5c", not bad5c, f"目标代际不符 {bad5c}" if bad5c else "ok"))
```

---

### P2-4：C11 检查器名称与规格不符

**严重程度**：P2
**源码位置**：`ledger.py:462-464`

**问题**：
```python
# C11 指纹一致（同 op 若出现不同指纹必须已被判 conflict）
bad11 = [a for a in d.anomalies if a[0] == "replay_conflict"]
out.append(("C11", not bad11, f"未判冲突的重放 {bad11}" if bad11 else "ok"))
```

规格 §9 表格中 C11 是"同 op 指纹一致；异指纹 `ID_CONFLICT`"。当前实现检查的是 `replay_conflict` 异常（在 `fold()` 中当 `prev[0] != e.fingerprint` 时记录）。

但这个异常在正常路径下**不应出现**（因为异指纹会被 `Ledger._idem()` 拒绝，返回 `ID_CONFLICT`，不会追加 APPLIED 事件）。

**触发条件**：只有手工构造日志、同一 `operation_id` 写入两条不同指纹的 APPLIED 事件，才会命中 `replay_conflict`。

**问题**：C11 实际上是在检查"日志完整性"，而不是"业务逻辑"。

**预期行为**：C11 应检查 `result_index` 与 `conflict_log` 的一致性

**实际行为**：检查 `anomalies`，范围过窄

**修复建议**：要么扩展 C11 的检查范围，要么将其改名为 C11a（日志完整性），另加 C11b（业务逻辑）。

---

## 测试覆盖问题

### T1：缺少 C5a 实时拒绝测试

**严重程度**：P0（测试缺失）
**测试位置**：`test_ledger.py:336-341`

**问题**：
```python
# C5a：旧代际消费新代际预留（手工日志）
fp = fingerprint(KIND_CONSUME, {"aid": "A", "resource": "cpu", "pool": "normal",
                                "reservation_id": "res-1", "qty": 1})
d5 = fold([ev(1, KIND_RESERVE, op="R", rid="res-1", qty=2, origin="R", gen=3),
           ev(2, KIND_CONSUME, op="C", fp=fp, rid="res-1", qty=1, gen=2)], CAP)
```

这条测试用 `fold()` 验证 C5a 能在重建时报红，但**未测试 `Ledger.consume()` 是否实时拒绝**。

**缺失测试**：
```python
l = Ledger(CAP, current_gen=5)
r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=5, operation_id="R1")
l.set_gen(3)
result = l.consume(aid="A", resource="cpu", pool="normal",
                   reservation_id=r["reservation_id"], qty=2, gen=3, operation_id="C1")
check("C5a 实时拒绝", result.get("class") == CLS_CONTEXT, "CONTEXT", str(result))
```

**当前实现下，这条测试会失败**（因为 P0-1）。

---

### T2：缺少 TRANSFER 转出量超限测试

**严重程度**：P1（测试缺失）
**测试位置**：无

**缺失场景**：
```python
l = Ledger(CAP)
r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="R1")
t = l.transfer(aid="A", target="B", resource="cpu", pool="normal",
               reservation_id=r["reservation_id"], qty=10, gen=0, operation_id="T1")
# 预期：BUSINESS 拒绝（qty > reserved_remaining）
# 实际：当前会拒绝（625 行检查 qty > r.reserved_remaining）
```

**当前实现能拒绝**（`ledger.py:624-625`），但测试套件未覆盖。

---

## 其他观察（非缺陷）

### O1：`occupied_remaining` 桶未被使用

**源码位置**：`Reservation` 数据类

**观察**：占用型资源未实现，所有 `occupied_remaining` 保持为 0。数据结构保留，但无业务路径。

**影响**：无（符合第一阶段范围）

---

### O2：`event_id` 生成方式简单

**源码位置**：`ledger.py:502`

**观察**：`event_id=f"ev-{self._event_no}"`，单进程内唯一，但跨进程/跨账本可能重复。

**影响**：第一阶段单进程无影响；若后续分布式部署需改进（如 UUID）。

---

### O3：`fingerprint()` 未处理浮点数

**源码位置**：`ledger.py:78-85`

**观察**：`_enc()` 只处理 `None/bool/int/str`，若未来引入浮点数 `qty`（如百分比预留），需扩展。

**影响**：当前无影响（所有 `qty` 是 `int`）。

---

## C1a-C14 检查器完整性审计

| 编号 | 规格要求 | 实现位置 | 负控制 | 判定 |
|---|---|---|---|---|
| C1a | 池级 reserved+consumed+unknown ≤ capacity | ✅ 358-360 | ✅ 8.1 | PASS |
| C1b | 占用型池级约束 | ❌ 未实现（占用型未实现） | — | 符合范围 |
| C2 | available ≥ 0 | ✅ 363-364 | ✅ 8.2 | PASS（但见 P1-3） |
| C3a | 全局等式 avail+r+c+u=cap | ✅ 366-372 | ✅ 8.1 | PASS（但注释有误，见 P1-4） |
| C3b | 占用型等式 | ❌ 未实现 | — | 符合范围 |
| C3c | 逐预留六桶恒等 | ✅ 375-377 | ✅ 8.3 | PASS |
| C4 | 溯源（双来源） | ✅ 380-398 | ✅ 8.4 | 部分（缺数量约束，见 P2-2） |
| C5a | 后续操作代际 >= 创建代际 | ✅ 401-410（重建） | ✅ 8.5 | **FAIL（实时拒绝缺失，见 P0-1/2/3）** |
| C5b | TRANSFER.gen >= 源.created_gen | ✅ 413-419（重建） | 无 | **FAIL（实时拒绝缺失，见 P1-1）** |
| C5c | 目标 created_gen = TRANSFER.gen | ❌ 未单独实现 | 无 | **FAIL（见 P2-3）** |
| C6 | 分类与 reason 匹配 | ✅ 423-433 | ✅ 8.6 | PASS |
| C7 | event_id 唯一 | ✅ 436-437 | ✅ 8.7 | PASS |
| C8 | 状态派生合法 | ✅ 440-442 | 保留 | PASS |
| C9 | TRANSFER 守恒 | ✅ 445-456 | ✅ 8.8 | PASS |
| C10 | 批次只对账一次 | ✅ 459-460 | ✅ 8.9 | PASS（但边界条件有歧义，见 P1-5） |
| C11 | 指纹一致 | ✅ 462-464 | 保留 | PASS（但范围过窄，见 P2-4） |
| C12 | RELEASE 来源合法 | ✅ 467-468 | ✅ 8.10 | PASS |
| C13 | UNKNOWN 只经 RECONCILE 退出 | ✅ 471-472 | 保留 | PASS |
| C14 | 顺序完整性 | ✅ 475 + fold:206-209 | ✅ 8.11 | PASS |

**总结**：
- C1a/C2/C3a/C3c/C4/C6/C7/C8/C9/C10/C11/C12/C13/C14：已实现，负控制覆盖充分
- **C5a/C5b/C5c：重建时检查正确，但实时拒绝缺失**（P0 缺陷）
- C1b/C3b：占用型未实现（符合第一阶段范围）

---

## 六桶恒等式与池级守恒验证

### 恒等式实现审计

**源码位置**：`Reservation.buckets`（`ledger.py:150-152`）

```python
@property
def buckets(self) -> tuple[int, int, int, int, int, int]:
    return (self.reserved_remaining, self.occupied_remaining, self.consumed_total,
            self.unknown_remaining, self.released_total, self.transferred_out_total)
```

**C3c 检查**：
```python
bad3c = [(rid, r.qty, sum(r.buckets)) for rid, r in d.reservations.items()
         if sum(r.buckets) != r.qty]
```

**验证**：✅ 六桶定义正确，C3c 检查逻辑正确

**测试覆盖**：
- 正常路径：✅ 1.3（RELEASE 后六桶）、1.6（TRANSFER 目标）、1.8（RECONCILE 后）
- 随机测试：✅ 9.2（240 步后 48 个预留全部恒等）

**判定**：PASS

---

### 池级守恒实现审计

**守恒等式**：`available + reserved + consumed + unknown == capacity`

**C3a 检查**：
```python
lhs = p["available"] + p["reserved"] + p["consumed"] + p["unknown"]
if lhs != p["capacity"]:
    bad3.append((k, lhs, p["capacity"]))
```

**测试覆盖**：
- 正常路径：✅ 六类事件后检查
- 负控制：✅ 8.1（人为破坏 consumed）
- 随机测试：✅ 9.3（240 步后池级等式成立）

**判定**：PASS

---

## 幂等性与 ID_CONFLICT 验证

### 幂等逻辑审计

**源码位置**：`ledger.py:509-516`

```python
def _idem(self, op: str, fp: str) -> dict[str, Any] | None:
    prev = self.derived.result_index.get(op)
    if prev is None:
        return None
    fp0, outcome = prev
    if fp0 == fp:
        return {"ok": outcome.startswith("APPLIED"), "replay": True, "outcome": outcome}
    return self._reject(op, fp, CLS_CONFLICT, "id_conflict")
```

**验证**：
1. 同 op + 同 fp → 返回首次结果 ✅
2. 同 op + 异 fp → `ID_CONFLICT` ✅
3. `ID_CONFLICT` 进 `conflict_log`，不覆盖 `result_index` ✅（`fold()` 中 221-222 行）

**测试覆盖**：
- ✅ 2.1-2.5（RESERVE/CONSUME 幂等）
- ✅ 3.6（ID_CONFLICT 独立分类）
- ✅ I1-I9（指纹测试）

**判定**：PASS

---

## TRANSFER 双侧原子性验证

### 原子性逻辑审计

**源码位置**：`ledger.py:289-302`（`_apply()` 中）

```python
elif e.kind == KIND_TRANSFER:
    q = e.qty or 0
    r.reserved_remaining -= q           # 源侧减
    r.transferred_out_total += q        # 源侧审计桶
    p["reserved"] -= q                  # 池减
    tgt = Reservation(                  # 目标侧创建
        reservation_id=e.target_reservation_id or "?", aid=e.target or "?",
        resource=e.resource, pool=e.pool, qty=q, reserved_remaining=q,
        origin_request_id=e.target_origin_request_id or e.operation_id,
        parent_reservation_id=rid, created_gen=e.gen)
    d.reservations[tgt.reservation_id] = tgt
    d.creation[tgt.reservation_id] = e
    d.events_by_res.setdefault(tgt.reservation_id, []).append(e)
    p["reserved"] += q                  # 池加回（左口袋到右口袋）
```

**验证**：
1. 源侧：`reserved_remaining -= q`，`transferred_out_total += q` ✅
2. 目标侧：新建预留，`reserved_remaining = q` ✅
3. 池级：`reserved -= q` 再 `+= q`，净变化为 0 ✅
4. `parent_reservation_id` 指回源 ✅
5. `origin_request_id` 分两份（源侧继承，目标侧开新根）✅

**测试覆盖**：
- ✅ 4.1-4.2（池 reserved/available 不变）
- ✅ 4.3（parent 指回）
- ✅ 4.4-4.5（幂等，不翻倍）
- ✅ 示例 G（三层守恒）

**判定**：PASS

---

## UNKNOWN / RECONCILE 逻辑验证

### 批次归属审计

**源码位置**：`ledger.py:304-333`（`_apply()` 中）

```python
elif e.kind == KIND_UNKNOWN:
    # ...
    d.batches[e.unknown_batch_id or "?"] = {
        "reservation_id": rid, "qty": q, "reconciled": 0, ...
    }
    d.unknown_batch_seen[e.unknown_batch_id or "?"] = ...

elif e.kind == KIND_RECONCILE:
    # ...
    b = d.batches.get(e.unknown_batch_id or "?")
    if b is not None:
        b["reconciled"] += 1
```

**验证**：
1. MARK_UNKNOWN 创建批次，`reconciled=0` ✅
2. RECONCILE 检查 `b["reconciled"] >= 1`，拒绝重复对账 ✅（`ledger.py:677`）
3. C10 检查 `reconciled > 1` ✅（但见 P1-5 边界条件）

**测试覆盖**：
- ✅ 5.1-5.3（对账流程）
- ✅ 5.4（非法来源被拒）
- ✅ 8.9（C10 负控制）

**判定**：PASS（但 P1-5 需修复）

---

## 事件重建与 ledger_seq 验证

### 顺序校验审计

**源码位置**：`ledger.py:206-209`（`fold()` 阶段一）

```python
for i, e in enumerate(events):
    if e.ledger_seq != i + 1:
        return Derived(ok=False, anomalies=[("seq_not_in_append_order", i, e.ledger_seq)])
```

**验证**：
1. **不排序**，按原始传入顺序遍历 ✅
2. 逐位校验 `seq == i + 1` ✅
3. 任何不匹配立即返回 `ok=False` ✅
4. C14 读取 `d.ok` ✅

**测试覆盖**：
- ✅ O4（seq 重复）
- ✅ O5（seq 缺口）
- ✅ O6（原始乱序 `[seq2, seq1]`）
- ✅ 6.1-6.5（追加失败与 seq 连续性）

**判定**：PASS

---

### seq 分配原子性审计

**源码位置**：`ledger.py:496-507`

```python
def _append(self, **kw: Any) -> Event:
    if self._fail_next_append:
        self._fail_next_append = False
        raise LedgerError("append failed (injected)")
    seq = self._next_seq        # ① 只读
    self._event_no += 1
    e = Event(ledger_seq=seq, event_id=f"ev-{self._event_no}", **kw)
    self._log.append(e)         # ② 追加
    self._next_seq += 1         # ③ 成功后才推进
    self.derived = fold(self._log, self._cap)
    return e
```

**验证**：
1. 失败时不推进 `_next_seq` ✅
2. 成功后才 `+= 1` ✅
3. REJECTED 也走这条路径（也占 seq）✅

**测试覆盖**：
- ✅ 6.1（失败抛异常）
- ✅ 6.2（seq 未推进）
- ✅ 6.3（日志未增长）
- ✅ 6.5（REJECTED 占 seq）

**判定**：PASS

---

## 资源池隔离与 reservation 所有权验证

### 池隔离审计

**数据结构**：
```python
pool: dict[tuple[str, str], dict[str, int]]  # (resource, pool) → {capacity, reserved, ...}
```

**验证**：
1. 不同 `(resource, pool)` 的容量独立 ✅
2. 操作必须指定 `resource + pool`，无法跨池 ✅
3. TRANSFER 只能同资源同池（`ledger.py:627-633`）✅

**测试覆盖**：
- ✅ 初始化时传入多池容量（`CAP` 包含 `(cpu, normal)`、`(bus, normal)`、`(cpu, safety)`）
- ⚠️ 未明确测试跨池转移被拒

**判定**：PASS（但缺跨池转移测试）

---

### 所有权审计

**数据结构**：
```python
class Reservation:
    aid: str  # 所有者
```

**验证**：
1. RESERVE 时指定 `aid` ✅
2. TRANSFER 创建新预留，`aid=target` ✅（`ledger.py:295`）
3. 后续操作不校验 `aid`（如 A 可以消费 B 的预留）⚠️

**潜在问题**：当前实现未强制"只有所有者能操作自己的预留"。如果业务层需要这个约束，需在 `consume/release` 中加入 `if r.aid != aid: reject()`。

**测试覆盖**：无跨 aid 操作的拒绝测试

**判定**：设计不明确（若允许跨 aid 操作则 PASS，若不允许则缺检查）

---

## 最危险的三个问题

### 1. P0-1/2/3：代际约束只在重建时检查，实时不拒绝

**危害**：
- 旧代际可以操作新代际预留，违反时间因果
- 账本实时 `checks()` 返回 PASS，但 `rebuild()` 后 C5a FAIL
- **数据写入时不阻断，只在审计时发现**，意味着已产生错误状态

**修复优先级**：P0（阻断性）

---

### 2. P1-3 + P1-4：池级 `available` 的重算与检查器来源不一致

**危害**：
- C2 用"存储值"（实为重算值），C3a 也用同样的值，但注释说"用存储值才能抓增量漂移"
- 当前逻辑下，`available` 每次 `fold()` 都被覆盖，无法追踪增量错误
- 若未来引入并发或增量更新，这个设计会成为重大隐患

**修复优先级**：P1（高风险）

---

### 3. P1-5：C10 只检查 `reconciled > 1`，边界条件不清晰

**危害**：
- 若 `reconciled` 因某种原因变成 `2+`，C10 能抓到
- 但若有路径能使 `reconciled` 在第二次拒绝后仍为 `1`，C10 不报警
- **语义不清晰导致的审计漏洞**

**修复优先级**：P1（影响审计可信度）

---

## 最小修复清单

### 立即修复（P0，阻断进入下一阶段）

1. **P0-1/2/3：在 `consume/release/mark_unknown` 中加入 `gen >= r.created_gen` 检查**
   - 修改位置：`ledger.py` 三个函数
   - 新增拒绝原因：`"gen_too_old_for_reservation"`
   - 新增测试：实时拒绝场景

2. **P1-1/2：在 `transfer/reconcile` 中加入同样检查**
   - 修改位置：同上
   - 确保所有操作实时拒绝代际违规

### 高优先级修复（P1，强烈建议）

3. **P1-3/4：统一池级检查器的数据来源语义**
   - 要么改注释，要么改实现
   - 明确 `available` 是"重算值"还是"累加值"

4. **P1-5：修正 C10 边界条件**
   - 改为 `reconciled not in (0, 1)` 或明确注释

### 建议修复（P2）

5. **P2-2：C4 增加转移数量约束检查**
6. **P2-3：实现 C5c 单独检查器**
7. **P2-4：扩展 C11 检查范围或改名**

### 测试补充

8. **T1：增加 C5a 实时拒绝测试**
9. **T2：增加 TRANSFER 超限测试**（已有实现，补测试）

---

## 最终判定

### A. 是否允许接入 Executor？

**❌ 不允许**

**理由**：
1. P0-1/2/3 使代际约束失效，可能导致"未来资源被过去消费"
2. 实时 `checks()` 返回 PASS，但状态已违规（只在 rebuild 时发现）
3. 若接入 Executor，错误状态会传播到运行期，影响调度决策

**修复后可允许条件**：
- P0-1/2/3 全部修复
- 增加 T1 测试并通过
- 重新审计代际约束的所有路径

---

### B. 是否允许进入 Fencing 阶段？

**❌ 不允许**

**理由**：
1. Fencing 需要账本能**证明**状态的正确性，而非"大概率正确"
2. P1-3/4 使池级检查器语义不清晰，无法给出可信审计
3. 分布式环境下，代际约束的缺失会被竞态放大

**修复后可允许条件**：
- P0 全修复
- P1-3/4 明确语义
- 增加并发竞态测试（如两个 gen 同时操作同一预留）

---

### C. 当前实现最危险的三个问题

见上文"最危险的三个问题"部分：
1. P0-1/2/3：代际约束只在重建时检查
2. P1-3/4：池级检查器数据来源不一致
3. P1-5：C10 边界条件不清晰

---

### D. 最小修复清单

见上文"最小修复清单"部分，共 9 项（P0: 2 项，P1: 2 项，P2: 3 项，测试: 2 项）。

---

## 审计总结

**正面**：
- 六桶恒等式、池级守恒、幂等性、TRANSFER 原子性、事件重建、seq 连续性均实现正确
- 负控制测试覆盖较充分（11 条），能抓到大部分数据损坏
- 代码结构清晰，职责分离（`fold` 负责派生，`Ledger` 负责实时校验）

**负面**：
- **代际约束只在重建时检查，实时不拒绝**（P0 级缺陷）
- 检查器数据来源语义不清晰（重算 vs 累加）
- 部分检查器逻辑不完整（C4 缺数量、C5c 未单独实现、C10 边界条件）

**建议**：
1. 立即修复 P0 缺陷，增加实时代际校验
2. 明确池级检查器的数据来源语义，或在设计文档中说明"为什么混用是安全的"
3. 补充测试覆盖（实时拒绝场景）
4. 在进入 Fencing 前，进行第二轮审计，重点关注并发竞态

**修复后可达到的状态**：
- 单线程、单进程、消耗型资源的**可信账本**
- 可接入 Executor 进行运行期资源分配
- 可作为 Fencing 阶段的基线（需增加并发测试）

---

## 附录：审计方法论

本次审计采用以下方法：

1. **代码优先，测试佐证**：先读源码找逻辑漏洞，再看测试能否抓到
2. **不预设正确**：即使测试通过，也检查"测试是否测了该测的"
3. **负控制必查**：检查器若无负控制，视为"未真正实现"
4. **边界条件优先**：重点审查 `>= 1` vs `> 1`、同 gen vs 跨 gen、空集 vs 单元素
5. **重建与实时双验证**：既检查 `fold()` 能否抓到坏日志，也检查 `Ledger` 能否拒绝坏请求

**未采用方法**：
- 形式化验证（时间限制）
- 属性测试 / fuzzing（需额外工具）
- 并发竞态测试（第一阶段单线程）

**后续审计建议**：
- 第二阶段（占用型）：重点审查 `occupied` 桶的所有路径
- 第三阶段（持久化）：审查崩溃恢复后的 seq 连续性
- 第四阶段（Fencing）：审查分布式环境下的 `ledger_seq` 生成与代际同步

---

**审计员签名**：Claude Opus 5.5（独立审计）
**审计完成时间**：2026-11-29
**下次审计建议**：P0 修复后、接入 Executor 前
