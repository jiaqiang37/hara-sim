# HARA 资源管理架构修复设计 v1.8（一致性补丁）

> 对应：工程指令 010
> 基线：v1.7（`HARA-资源管理修复设计-v1.7-20261128.md`）
> 日期：2026-11-28
> 状态：**设计修订稿，未实施**。未修改源代码、测试、场景、`features.json`。

**标注**：【规范】/【新增】/【撤回】v1.7 被推翻 /【假设】/【待裁决】

---

## 0. 本轮修订摘要

| # | v1.7 的缺口 | v1.8 |
|---|---|---|
| 1 | epoch 变化只重置版本，未停产旧授权 | 视图分 `consumable` / `diagnostic`，epoch 变化即冻结消费（§1） |
| 2 | POISONED 依赖"通知到达" | 主机制改为 **epoch 变化**（重启必然发生）；通知只是加速器（§2） |
| 3 | Safety bus 只有"预留/使用"两段 | 三层：独立通道 / 只读记账投影 / 审计；**ACL 不得解释为 Safety 授权**（§3） |
| 4 | RECOVERY 用自治体自述记忆 | 改为 **TaskAuthority 签发的凭据**，Coordinator 只验不接管（§4） |
| 5 | digest 字段不全、canonical 未定义 | 覆盖 6 类字段 + 规范化规则 + 明确不等于消息认证（§5） |
| 6 | 增量追赶可能重复追加 | 临时 buffer + 成功后原子提交；全量重建不破坏旧 trace（§6） |
| 7 | "发送前硬限制"与"发送后审计"混写 | 拆为 **预扣（硬）** 与 **结算（软）** 两段，给四种失败算例（§7） |
| 8 | 窗口时序未定义 | 单调仿真时钟 + 窗口由时间推导 + 跨窗口报文规则（§8） |
| 9 | 解除权限未分主体 | 七 cause 的解除主体与证据条件表（§9） |
| 10 | L3 只写"txn_id 一致" | 以物理区间定义候选批次；厘清与 R13/R17 的职责边界（§10） |

---

# 一、P0-1：epoch 切换与旧授权隔离

## 1.1 v1.7 的缺口

v1.7 §1.3 只说"epoch 变则重置 `applied_version=-1`"，**没有说旧授权怎么办**。后果：

```
E1 会话：Agent 持有 lease L1（qty 15，expires 很远）
Coordinator 重启 → E2，ACL 全新（没有 L1）
Agent 在拿到 E2 快照之前，仍按本地视图使用 L1 → 消耗了 E2 账上不存在的额度
```

这不是"撤销延迟"，是**跨会话的幽灵消费**。

## 1.2 修正：双视图【新增】

```
Agent 本地状态：
    consumable:  dict[lease_id -> GrantView]    仅此可消费
    diagnostic:  dict[lease_id -> GrantView]    只读留档
    applied_epoch: str
    applied_version: int
```

规则：

| 事件 | 动作 |
|---|---|
| 发现 `snapshot.coordinator_epoch != applied_epoch` | **立即**：`diagnostic.update(consumable)`；`consumable.clear()`；`applied_epoch = new`；`applied_version = -1`；记 `grant_freeze_begin` |
| 应用新 epoch 的 `usable=true` 快照 | 用快照填充 `consumable`；记 `grant_freeze_end`，并在 trace 写 `freeze_duration_us` |
| 恢复后 | `diagnostic` 保留（供审计），**永不回流** `consumable` |

**核心**：旧视图不是"删除"，是"移出可消费集合"。保留是为了事后能回答"它当时用了什么"。

## 1.3 必须承认的代价

epoch 切换后到首次快照之间是**授权真空期**（`grant_freeze` 窗口）。

| 主体 | 真空期行为 |
|---|---|
| Safety | 不受影响（硬件直连不经 ACL，§3） |
| 普通自治体 | **不得发起运动/新资源消费**；只能做本地无资源动作 |
| 已下发但未完成的动作 | 由既有 executor TTL 与 Safety HOLD 兜住，不由资源层处理 |

这是**正确的保守**：新会话的账本不知道旧授权，继续用就是越权。真空期长度可观测（`freeze_duration_us`），但**不设上限**（因为取决于重启到首个 pull 的时延，【待裁决】D17）。

## 1.4 时序图（交付物 3）

```
Agent                                   Coordinator
consumable={L1,L2} applied=E1,v=12
   │
   │ ✗ Coordinator 重启 → epoch=E2
   │ request/hello ────────────────────▶│
   │◀── epoch=E2 ───────────────────────│
   │ ① epoch≠E1 → diagnostic←consumable；consumable=∅
   │    applied=E2, v=-1；freeze_begin
   │    （此刻起 L1/L2 不可消费；仍在 diagnostic 供审计）
   │ pull(E2,P1) ──────────────────────▶│
   │◀── snapshot(E2,P1,v=3,usable=true)─│
   │ ② 四条件全过 → consumable=快照.valid
   │    freeze_end，记录时长
   │
   │ 若 E1 的迟到快照到达 → epoch≠applied → 丢弃（永不满足 ①）
```

---

# 二、P0-2：POISONED 与迟到快照

## 2.1 v1.7 的问题

v1.7 §4.1 第 ② 条写"若已收到 POISONED 通知 → 拒绝"。**这依赖通知到达**，而通知可能丢失或延迟，正是指令点出的缺陷。

## 2.2 修正：主机制改为 epoch，通知降为加速器【新增】

关键事实：**POISONED 必然导致 fail-stop 与进程重启**（v1.6 §6.2）。重启后 epoch 必变。因此：

```
"是否处于旧会话的 POISONED 状态" ≡ "epoch 是否变了"
```

所以 Agent 不需要理解 POISONED，只需要执行 §1 的 epoch 规则。**通知丢失不影响正确性**。

| 机制 | 作用 | 丢失后的后果 |
|---|---|---|
| `epoch` 变化（主） | 冻结旧授权 | **无**（重启必然发生） |
| POISONED 通知（辅） | 提前冻结，缩短窗口 | 仅延长"仍在使用旧授权"的时间，直到 expires 或重启 |
| `usable=false`（辅） | 阻止新授权进入 | 无（不满足四条件） |

## 2.3 四种乱序场景与处置（交付物 4）

| # | 场景 | 处置 |
|---|---|---|
| S1 | HEALTHY 快照生成 → POISONED → 快照才到达（同一 epoch） | **允许应用**（生成时账本健康，授权真实存在）；标记 `derived_from_pre_poison=true`；到期不再续 |
| S2 | 同上，但 Agent 已收到 POISONED 通知 | 也可应用（授权是真的），但**不得据此扩张**；仅填充 consumable，且立即记 `poisoned_observed` |
| S3 | POISONED 后生成快照（`usable=false`） | 拒绝（四条件第 ④ 条失败） |
| S4 | 重启后 E2 的 HEALTHY 快照 | 正常应用；E1 的一切已随 §1 冻结并留档 |

**为什么 S1/S2 允许应用**：那批授权在 ACL 里真实存在，拒绝应用会造成"账上有、手上无"，与 §4.3（v1.7）反对的空快照清零同源。代价是"用到期"，可接受。

## 2.4 已应用授权在 POISONED 后的消费规则

| 项 | 规则 |
|---|---|
| 消费 | **允许**，直到 `expires_us` 或 epoch 变化（以先到为准） |
| 续期 | **禁止**（无 Coordinator 可提交） |
| 扩张 | **禁止**（新申请必然被拒） |
| 撤销 | 若收到撤销通知则立即失效；未收到则按上面两条兜底 |

## 2.5 三职责分离

| 视图/职责 | 归属 | 内容 |
|---|---|---|
| `consumable` | Agent | 可消费授权 |
| `diagnostic` | Agent | 历史授权留档（只读） |
| **进程停机** | **仿真/运行时**（不是 Agent，也不是 Coordinator） | 收到 POISONED → 终止；Agent 不判断"该不该停机" |

这条是防止职责膨胀：Agent 只做"停用"，不做"停系统"。

---

# 三、P0-3：Safety bus 三层边界

## 3.1 三层（交付物 5）

```
┌─────────────────────────────────────────────────────────────┐
│ 第一层：物理/逻辑独立通道                                     │
│   Safety 心跳、急停、告警报文                                 │
│   —— 走既有帧类型与优先级（modules.py 既有语义）              │
│   —— **不经过** ResourceCoordinator / ACL / bus 配额门        │
└─────────────────────────────────────────────────────────────┘
                    │ 只读投影（单向）
                    ▼
┌─────────────────────────────────────────────────────────────┐
│ 第二层：ACL 记账投影（只读）                                   │
│   safety 的 critical hold（qty = bus_safety_reserved）        │
│   —— 用于守恒核算与审计                                       │
│   —— **不得解释为"Sаfety 有发送权"**                          │
└─────────────────────────────────────────────────────────────┘
                    │ 观测
                    ▼
┌─────────────────────────────────────────────────────────────┐
│ 第三层：审计                                                  │
│   bus_safety_used(w) vs bus_safety_budget                     │
│   超用 → safety_bus_exhausted（只记录，不阻断 Safety）        │
└─────────────────────────────────────────────────────────────┘
```

## 3.2 四个量的关系【新增】

| 量 | 含义 | 谁决定 |
|---|---|---|
| `bus_safety_reserved` | **容量预留**：为 Safety 划出的份额（天花板） | 配置 |
| `bus_safety_budget(w)` | **每窗口预算**：本窗口允许的字节数 | 启动时以 critical hold 落账，**之后不可变** |
| `bus_safety_used(w)` | **实际消费** | 运行时累计 |
| `budget − used` | 本窗口余量 | 计算 |

关系：

```
bus_safety_reserved == bus_safety_budget(w)     对每个窗口恒定
bus_safety_used(w) 可超 budget → 记 exhausted（不阻断）
budget 用不满 → **不归还** normal 池（与 cpu/ram 的 reserve 同口径）
```

## 3.3 与 ACL 的关系（关键澄清）

**ACL 里关于 Safety bus 的一切都是"只读投影"**：

| ACL 中有什么 | 含义 | 不是什么 |
|---|---|---|
| `HoldOpened(pool="safety", resource="bus", qty=8KiB)` | 记账：Safety 占了 8KiB 配额 | **不是**发送许可 |
| `held_safety(bus) ≤ reserve(bus)` | 记账约束 | **不是** Safety 的可用性前提 |

规则：

1. **Safety 能发**，是因为 Safety 体系允许（硬线/优先级），**不是因为 ACL 给了额度**；
2. **ACL 记账失败**（例如 POISONED）**不得**阻止 Safety 发送；
3. 资源层**只记录** Safety 的消费，不参与其放行判定。

## 3.4 不动的部分

- `modules.py` 的 Safety 硬件直连（`_zero` 写 `world.apply_actuators`）——不动；
- Arbiter 令牌体系与 `ARB_PRIORITY`——不动；
- Safety 帧类型与优先级——不动。

---

# 四、P0-4：RECOVERY 凭据（外部签发）

## 4.1 v1.7 的缺陷

v1.7 §11.1 的 RECOVERY 凭据是 `(task_id, goal_id)` 且"该自治体在自己的记忆里确有记录"——**自述证据**。自治体可以因为记忆被污染、或干脆撒谎而通过。

## 4.2 修正：TaskAuthority 签发【新增】

```python
@dataclass(frozen=True)
class RecoveryCredential:
    cred_id: str
    aid: str                  # 绑定到具体自治体
    task_id: str
    goal_id: str
    degraded_cycle_id: str    # 绑定到具体这一次 DEGRADED 周期
    issuer: str               # 固定 "task_authority"
    issued_us: int
    valid_until_us: int
    nonce: str
    # 状态不在此结构里：使用状态由 Ledger 侧的一次性消费记录表达
```

**签发者**：TaskAuthority（既有的"任务管理"角色，**不是** ResourceCoordinator）。v1.8 只定义接口与验证规则，不实现签发逻辑，也不把任务管理搬进 Coordinator。

**验证（ResourceCoordinator 侧，只做四项）**：

```
① issuer == "task_authority"
② cred.aid == 请求方 aid ∧ cred.task_id == 请求携带的 task_id
③ now < valid_until_us
④ 该 cred_id 尚未被消费（一次性）
全过 → 允许 RECOVERY 申请；消费时写 `RecoveryCredUsed(cred_id, txn_id)`
任不过 → DENY(no_task_credential)
```

**Coordinator 不做的事**（防止职责膨胀）：

- 不判断"该任务是否仍需恢复"；
- 不签发凭据；
- 不维护 DEGRADED 周期状态（`degraded_cycle_id` 由自治体提供、由 TaskAuthority 在签发时核过）。

## 4.3 签发 / 验证 / 使用 / 失效流程（交付物 6）

```
自治体进 DEGRADED(cycle=C7)
   │ 向 TaskAuthority 请求恢复凭据
   ▼
TaskAuthority（可信任务模块）
   │ 校验：该 aid 确有此 task/goal；cycle 连续
   │ 签发 RecoveryCredential(cred_id=RC1, aid, task_id, goal_id, cycle=C7,
   │                          valid_until=now+Δ, nonce)
   ▼
自治体 ── RECOVERY 申请(task_id, cred_id=RC1) ──▶ ResourceCoordinator
                                                   │ 四项验证
                                                   │ 通过 → 建租约（补到 agent_floor）
                                                   │ 写 RecoveryCredUsed(RC1, txn)
                                                   ▼
                                              cred 状态=USED（一次性）
   ── 失效路径 ──
   · 过期：now ≥ valid_until → 拒
   · 周期结束：自治体退出 DEGRADED → cycle 不再匹配 → 未用凭据作废
   · 任务完成/取消：TaskAuthority 撤销 → 显式 Revoked 记录（未实现，标【待裁决】D18）
```

---

# 五、P1-5：`snapshot_digest` 的字段与规范化

## 5.1 覆盖字段（交付物 7）

必须覆盖**所有影响授权准入与行为**的字段：

| 层 | 字段 |
|---|---|
| 身份/关联 | `coordinator_epoch`, `pull_id` |
| 版本 | `snapshot_version` |
| 模式 | `ledger_mode`, `usable` |
| 授权体 | `valid[]` 每一项：`lease_id`, `resource`, `qty`, `purpose`, `expires_us`, `acl_version`, `state` |

**不覆盖**的：`generated_us`（时间戳，随机无关）、任何浮点。

## 5.2 Canonical 规则

```
① 编码 UTF-8，无 BOM
② 结构化编码按固定顺序拼接，字段间分隔符 \x1f（US），记录间 \x1e（RS）
③ valid[] 按 (lease_id) 升序排序（ASCII 字节序）
④ 整数：十进制、无前导零、无正号
⑤ 禁止浮点；所有量用整数（微秒 / 字节 / 计数）
⑥ 字符串：原样输出（不转义、不加引号），若含 \x1f/\x1e 则先拒绝（视为非法输入）
⑦ 布尔写作 "0"/"1"
⑧ 末尾追加 \x1f 作为终止符，防止前缀碰撞
⑨ 哈希：SHA-256，输出小写十六进制
```

## 5.3 保证边界（必须保留）

| 保证 | 不保证 |
|---|---|
| 同 `(epoch, version)` 内容相同则 digest 相同 | **不是消息认证**：无密钥，任何人可重算 |
| 内容不同则 digest 不同（抗碰撞依赖 SHA-256） | 不防主动伪造（伪造者改内容同时改 digest 即可） |
| 可检测"同版本内容漂移" | 不提供机密性与完整性签名 |

需要真认证时升级为 HMAC（与 D10 同源），本代不做。

---

# 六、P1-6：Trace 投影恢复的原子性

## 6.1 增量追赶：避免重复追加【新增】

```
try_project():
    buf = []
    for t in committed[last_projected_txn+1 :]:
        buf.extend(project(t))
    # 全部构造成功后才落地
    trace.extend(buf)                      # 单点提交
    last_projected_txn = committed[-1]
    trace_lag = False
except Exception:
    # buf 丢弃，trace 与 last_projected_txn 均不变 → 不会重复
    trace_lag = True; trace_failures += 1
```

**关键**：`last_projected_txn` **只在落地成功后推进**，因此失败后重试从原位置开始，不会重复。

## 6.2 全量重建：不破坏旧数据【新增】

```
rebuild():
    new_buf = flatten(project(t) for t in all_committed)   # 先在临时区构建
    if ok:
        old = trace
        trace = new_buf                                     # 原子替换
        archive(old, reason="replaced_by_rebuild")          # 旧数据归档，不丢弃
        last_projected_txn = all_committed[-1]
    else:
        trace 保持原样                                      # 失败不破坏诊断数据
        escalate: → POISONED（ACL 本身不可派生）
```

## 6.3 R6 三阶段（保留 v1.7）

| 阶段 | R6 |
|---|---|
| `trace_lag=True` | 跳过判定（否则每次失败必红，信号无效） |
| 重建中 | `r6_suspended` 事件，暂停 |
| 重建完成 | 立即全量比对一次，恢复常态 |

---

# 七、P1-7：bus 发送前原子预扣

## 7.1 两段必须分开【新增】

| 段 | 性质 | 时机 | 动作 |
|---|---|---|---|
| **预扣** | **硬限制** | 发送前 | `reserve_send(aid, bytes)`：检查 `used + in_flight + bytes ≤ hold`；通过则 `in_flight += bytes` |
| **结算** | **软审计** | 结果返回时 | `used += actual; in_flight -= bytes`；若 `used > hold` → `bus_overrun` 事件 |

**不得把结算写成硬限制**（v1.7 R24 的措辞已改过一次，v1.8 进一步把"预扣"单列）。

## 7.2 并发发送的原子性

```
reserve_send 必须是**单一原子操作**（在单线程仿真里即"无 yield 的一段代码"）：
    if used + in_flight + bytes > hold: return REJECT
    in_flight += bytes
    return OK
```

若未来多线程：需要锁或用"比较并交换"；v1.8 声明**只保证单线程**（与 ACL 同口径）。

## 7.3 四种结算情形（交付物 9）

设 `hold=16KiB`，本窗口已 `used=10KiB`。

| # | 情形 | 预扣 | 结算 | 结果 |
|---|---|---|---|---|
| 1 | 请求 2KiB，响应 3KiB | 预扣 5KiB（按估计）→ `in_flight=5`，检查 10+5≤16 ✓ | `used += 5` → 15；`in_flight -= 5` | 正常，剩 1KiB |
| 2 | 发送失败（未发出） | 预扣 5KiB | `used += 0`；`in_flight -= 5` | 额度全额退回 |
| 3 | 部分发送（只发出 2KiB） | 预扣 5KiB | `used += 2`；`in_flight -= 5` | 按实际计；剩 4KiB |
| 4 | 流式响应，长度未知 | 预扣**上限估计** 8KiB → 10+8≤16 ✓ | 实际 12KiB → `used=22` > 16 | **bus_overrun 6KiB**（软审计）；下一窗口申请降档；**不追回已发** |
| 5 | 流式且预扣就不够 | 预扣被拒（10+8=18>16） | — | 发送前即拒（硬门生效） |

情形 4 是重点：**预扣是估计、结算按实际、超了只记不追**。这才是"软硬分离"的准确表述。

## 7.4 与 Safety 的关系

Safety 的发送**不经过** `reserve_send`（§3.1 第一层）。因此上表只适用于 `app_bus`。

---

# 八、P1-8：窗口时序

## 8.1 单调时钟【新增】

- **只允许使用仿真时钟** `engine.now_us`（单调、整数微秒）；
- **禁止**读系统时间（`time.time()` / `Get-Date`）进入任何结算逻辑；
- 显式声明：本设计对"系统时间被调整"天然免疫，因为不使用它。

## 8.2 窗口编号与推导

```
window_us = 100_000                     # = tick 周期
w(now) = now_us // window_us            # 整数除法，单调不减
```

**窗口由时间推导，不由 tick 触发定义**：即使某个 tick 被延迟或漏执行，`w(now)` 仍然正确；漏掉的窗口在下次结算时按 `w` 补齐（可能一次补多个窗口，记 `skipped_windows`）。

## 8.3 tick 延迟 / 漏执行的处置

| 情形 | 处置 |
|---|---|
| tick 延迟 50ms | 结算发生在延迟后的时刻，但不改变 `w` 的归属 |
| 漏执行整窗 | 该窗口计为"零使用"（保守：不虚增）；记 `missed_window` |
| 连续漏多窗 | 同上逐窗补；`skipped_windows += n` 并告警 |

## 8.4 跨窗口报文

| 项 | 规则 |
|---|---|
| 请求 | 计入**预扣发生时刻**的窗口 |
| 响应 | 计入**响应到达时刻**的窗口 |
| `in_flight` | 跨窗口持有；到达时在**到达窗口**结算 |
| 若 `in_flight` 跨越窗口且持有已到期 | 结算照常（债务不清零），并记 `cross_window_debt` |

【假设】v1.8 不处理"持有到期导致 in_flight 无处记账"的极端情形，只记录债务。

---

# 九、P1-9：健康原因的解除权限

## 9.1 解除权限表（交付物 10）

| cause | 类型 | 解除主体 | 证据条件 | 可否自动 |
|---|---|---|---|---|
| `resource_gap` | auto | 系统（派生） | `held ≥ agent_floor` 且任务所需资源满足 | ✅ |
| `dependency_unavailable` | auto | 系统 | 依赖方可用性恢复 | ✅ |
| `verify_failed` | auto | 系统 | 重新验证 `PASS` | ✅ |
| `coordinator_isolated` | auto | 系统 | 恢复且核对完成（版本+集合） | ✅ |
| `integrity` | manual | **审查者/运维** | 碰撞停止 + 全量核对一致 + 显式 `clear` | ❌ **不得自动** |
| `operator` | manual | 人工操作者 | 显式 `clear(cause, by, reason)` | ❌ **不得自动** |
| `safety_hold` | manual | **只能 Safety** | Safety 体系解除 | ❌ 资源层不得解除 |

## 9.2 合并规则

```
DEGRADED → ACTIVE ⇔ 所有 auto cause 消失 ∧ 所有 manual cause 已被其授权主体显式清除
```

## 9.3 与 v1.7 的差异

v1.7 §13.1 只分了"自动/显式"两类，未给**解除主体**与**证据条件**。v1.8 补齐，并明确 `integrity` 与 `operator` **不得自动解除**、`safety_hold` **只能 Safety 解除**。

---

# 十、P1-10：批次 L3 的精确定义与职责边界

## 10.1 候选批次 = 物理区间【新增】

```
candidate_batch(txn) := _log[i_open .. i_term]
    其中 i_open = 第一条 kind==TxnOpened ∧ txn_id==txn 的下标
         i_term = 该下标之后**第一条** kind ∈ {TxnCommitted, TxnAborted} ∧ txn_id==txn 的下标
    若任一端点不存在 → 无候选批次（走 R17 的孤儿路径）
```

**L3 校验**：区间内**所有**记录的 `txn_id == txn`。

## 10.2 三条规则的职责边界（避免重复实现）

| 规则 | 管什么 | 不管什么 | 输出 |
|---|---|---|---|
| **R13** | 计数与位置：头唯一（1 条）、终止唯一（1 条）、哨兵在最末 | 区间内内容 | `R13_violation(kind)` |
| **L3** | 区间内 `txn_id` 一致性 | 计数、位置、类型合法性 | `L3_violation(seq, expected, actual)` |
| **R17** | 整体完整性判定与处置（排除派生 + POISONED） | 具体违规细节 | `orphan/poison` 事件 |

调用顺序：先取区间（§10.1）→ R13 计数 → L3 内容 → L5 类型 → 汇总给 R17 处置。

## 10.3 负向案例（交付物 11，v1.8 扩充）

| # | 构造（`_log` 片段） | R13 | L3 | L5 | 处置 |
|---|---|---|---|---|---|
| N1 | `[Opened(A), Opened(A), Committed(A)]` | ✗ 头不唯一 | ✓ | ✓ | 排除 + POISONED |
| N2 | `[Opened(A), HoldOpened(A)]` | ✗ 无终止 | ✓ | — | 排除 + POISONED |
| N3 | `[Opened(A), HoldOpened(B), Committed(A)]` | ✓ | ✗ B | ✓ | 排除 + POISONED |
| N4 | `[Opened(A), HoldOpened(A), Opened(B), …, Committed(A)]` | ✗ 头不唯一（区间内） | ✗ | — | 排除 + POISONED |
| N5 | `[Opened(A), HoldOpened(A), Committed(A)]` | ✓ | ✓ | ✓ | **合法** |
| N6 | `[Opened(A), HoldOpened(A), Aborted(A)]` | ✓ | ✓ | ✗ abort 带 ops | 排除 + POISONED |
| N7 | `[HoldOpened(A)]` | ✗ 无头 | — | — | 排除 + POISONED（无头 ops） |
| N8 | `[Opened(A), Committed(A), Committed(A)]` | ✗ 终止不唯一 | ✓ | — | 排除 + POISONED |
| N9 | `[Opened(A), Committed(A), HoldOpened(A)]` | ✗ 哨兵不在末（区间截断） | — | — | 排除 + POISONED |
| N10 | `[Opened(A), Opened(B), Committed(B)]`（A 无终止） | A：无终止 | B：✓ | B：✓ | A 排除 + POISONED（B 亦不采信，因账已污染） |

N10 说明：**一旦 POISONED，正常批次也不再采信**（§2.5 三职责分离：停机职责在运行时）。

---

# 十一、修订后的不变式（交付物 12）

> 按指令要求：**不新增编号**，只修订现有 R10/R13/R17/R18/R19/R24–R29。

| 编号 | v1.8 内容 | 修订点 |
|---|---|---|
| R10 | a) `agent_floor ≤ maximum` b) `safety_floor ≤ reserve ≤ capacity` c) `held_safety ≤ reserve` d) `available_normal ≥ 0` e) `held_normal ≤ capacity − reserve` f) **bus 专用通道：`reserved == budget(w)` 恒定；`used` 可超但只审计；ACL 仅只读投影** | 补 f（Safety bus 三层） |
| R13 | 计数与位置：a) 头唯一 b) 终止唯一 c) 哨兵最末 d) `BootConsumed` 每 boot_id ≤1；**候选批次由 §10.1 的物理区间定义** | 补区间定义，明确不查内容 |
| R17 | 完整性：L1–L5 全真 + `len == batch_len`；**L3 按区间查 txn_id 一致**；abort 批禁 ops；无头 ops 与孤儿均排除 + POISONED；**POISONED 后正常批次亦不采信** | 补 L3 定位与 N10 语义 |
| R18 | `DELIVERED ≡ APPLIED`；**epoch 变化即刻冻结 consumable（转 diagnostic）**；仅 COMMITTED/SNAPSHOTTED 不可用 | 补冻结 |
| R19 | 台账自洽 + a) 关联 (pull_id, version, epoch) b) `version ≥ lease.acl_version` c) Ack 必有 Applied d) lease 曾在 valid 中出现 e) **同一 (epoch,version) 的 digest 必须一致** | 补 e |
| R24 | a) **预扣为硬限制**（发送前原子检查）b) **结算为软审计**（超用只记录）c) 两段不得混用 | 拆分表述 |
| R25 | 快照准入四条件（epoch / pull_id / version 单调 / usable）+ **epoch 不等时先执行冻结再准入** | 补冻结顺序 |
| R26 | 版本-内容唯一：同 `(epoch,version)` 必同 digest；碰撞计次；≥K → `DEGRADED(integrity)` | 补 digest 规则引用 §5 |
| R27 | POISONED 不下发可用快照（`usable=false`）；**迟到快照按 S1–S4 处置**；已应用授权可用到 expires 或 epoch 变化 | 补乱序规则 |
| R28 | 任务凭据：MAINTAIN 用 `lease_id`；**RECOVERY 用 TaskAuthority 签发的 `RecoveryCredential`（一次性）**；Coordinator 只验不接管 | 改为外部签发 |
| R29 | 健康退出：auto 全消 ∧ manual 全清；**解除主体与证据条件按 §9.1** | 补主体表 |

---

# 十二、v1.7 → v1.8 修改对照（交付物 1）

| v1.7 | v1.8 | 理由 |
|---|---|---|
| epoch 变化只重置版本 | 冻结 consumable→diagnostic，新快照才重建 | 防跨会话幽灵消费 |
| POISONED 依赖通知 | 主机制改为 epoch；通知仅加速 | 通知可丢 |
| 快照迟到未分场景 | S1–S4 四场景表 | 乱序需分类处置 |
| Safety bus 两段 | 三层（通道/只读投影/审计）+ 四量关系 | 明确 ACL 非授权 |
| RECOVERY 用自述记忆 | TaskAuthority 签发，四项验证 | 自述不可信 |
| digest 字段不全 | 六类字段 + 九条 canonical | 需可复算 |
| 追赶可能重复 | 临时 buffer + 成功才推进指针 | 幂等 |
| 全量重建可能破坏旧数据 | 先构建后替换 + 归档旧数据 | 保护诊断 |
| 发送前/后混写 | 预扣（硬）/ 结算（软）+ 五算例 | 语义分离 |
| 窗口时序未定义 | 单调仿真时钟 + 由时间推导 + 跨窗口规则 | 防倒退/重复结算 |
| 解除未分主体 | 七 cause 权限表 | 防自动清除 |
| L3 只写"一致" | 物理区间定义 + R13/L3/R17 职责边界 | 防重复实现 |

---

# 十三、关闭表（交付物 2）

| 项 | 关闭 | 位置 |
|---|---|---|
| P0-1 epoch 隔离 | ✅ 双视图 + 真空期承认 | §1 |
| P0-2 POISONED 与迟到 | ✅ epoch 主机制 + S1–S4 + 消费规则 | §2 |
| P0-3 Safety bus 三层 | ✅ 四量 + 只读投影 + 不动既有路径 | §3 |
| P0-4 RECOVERY 凭据 | ✅ TaskAuthority 签发 + 四项验证 | §4 |
| P1-5 digest | ✅ 字段 + canonical + 边界 | §5 |
| P1-6 投影恢复 | ✅ 幂等追赶 + 原子替换 | §6 |
| P1-7 预扣与结算 | ✅ 硬/软分离 + 五算例 | §7 |
| P1-8 窗口时序 | ✅ 单调时钟 + 推导 + 跨窗口 | §8 |
| P1-9 解除权限 | ✅ 七 cause 表 | §9 |
| P1-10 L3 定义 | ✅ 区间 + 三规则边界 + 10 负例 | §10 |

---

# 十四、未决事项与保证边界（交付物 12–13）

## 14.1 待裁决

| # | 事项 | 状态 |
|---|---|---|
| D1–D16 | 沿用（features.json 断言 / VERIFY 规则 / T_grace / QUIESCING 阈值 / safety_floor / D6 SafetyGrant PENDING / W_max / timeout_expected / 外部推理计额 / HMAC / bus_overuse 惩罚 / POISONED 导出 / 碰撞 K / 投影失败 N / MAINTAIN 次数 / bus maximum 硬约束） | 全部未裁决 |
| **D17** | `grant_freeze`（epoch 切换后的授权真空期）是否设上限 | 【新增】 |
| **D18** | TaskAuthority 撤销凭据的机制（`Revoked` 记录未实现） | 【新增】 |
| **D19** | 跨窗口 `in_flight` 债务是否影响下一窗口预扣（当前只记录） | 【新增】 |

## 14.2 保证边界

| 层面 | 保证 | **不保证** |
|---|---|---|
| epoch 隔离 | 旧会话授权在 epoch 变化时立即停止消费 | 真空期长度为 0（存在 `grant_freeze`） |
| POISONED | 通过 epoch 变化必然隔离；通知丢失不致越权 | 通知必达；POISONED 前已生成的授权会被撤回（只用到 expires） |
| Safety bus | 独立通道不经 ACL；记账为只读投影 | ACL 能影响 Safety 放行（不能） |
| RECOVERY | 凭据由外部签发、一次性、绑定 cycle | 凭据签发者的可用性；凭据撤销机制（D18） |
| digest | 同版本内容漂移可检测 | 消息认证、抗主动篡改 |
| bus 预扣 | 单线程下原子 | 多线程原子性 |
| 窗口 | 仿真时钟单调、窗口不倒退 | 真实时钟接入后的行为 |
| 投影恢复 | 追赶幂等、重建不破坏旧数据 | ACL 损坏后仍能重建（→ POISONED） |
| 持久化 | **无** | 任何重启一致性 |

---

**本轮到此为止。未修改任何源代码、测试、场景或 `features.json`。等待独立架构验收。**
