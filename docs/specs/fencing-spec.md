# HARA Fencing 详细设计（SPEC）

> 日期：2026-11-29（**014 修订**）
> 状态：**设计稿，未实施**。
> 前置事实：现有代码中 `fencing`、`epoch` 命中 **0**（基线冻结文档 §2）。

**014 修订摘要**：闭合重启语义缺口（§3.2 范围收缩、§3.3 状态矩阵、§3.4 三种状态变化严格区分、§5 场景 F1–F7）。旧代际"永不回退"只在**单个 PRE 生命周期内**成立；跨重启不在第一阶段验证范围。

---

## 0. 一条必须写在前面的禁令

> **Coordinator 生成新代际的 Token ≠ 所有受保护资源入口已完成旧代际隔离。**

这条是第一公理。它决定：

1. 新代际是**两阶段**的：`ISSUED`（签发）与 `CONFIRMED`（确认安装）；
2. 确认之前，**不得宣称**"旧授权已被围栏"，只能宣称"新授权已可签发"。

---

## 1. 三个不同的权威

| 权威 | 拥有什么 | 不拥有什么 |
|---|---|---|
| **Coordinator** | **代际签发权** | 不决定某入口是否已安装；不验证本地授权 |
| **Resource Executor** | **本地授权验证权** | 不签发代际；不维护全局最高代际 |
| **受保护资源入口（PRE）** | **最高已接受代际的维护权**（barrier owner） | 不签发；不替 Executor 做业务判断 |

---

## 2. Fencing Token 的结构与范围

```python
@dataclass(frozen=True)
class FencingToken:
    token_id: str
    gen: int
    coordinator_id: str
    scope: tuple[str, ...]   # 作用的入口集合
    issued_us: int
    expires_us: int
    nonce: str
    mac: str                 # 现有实现的 HMAC 式占位
```

| 维度 | 规则 |
|---|---|
| 资源 | 只对 `scope` 内入口有效 |
| 时间 | `expires_us` 到点即失效，与 `gen` 无关 |
| 权限 | 只授权执行/占用，**不授权签发** |
| 地域 | 第一阶段单节点，`scope` 全指向本节点入口 |

---

## 3. 重启语义（014 核心修订）

### 3.1 原问题（必须保留记录）

旧规范同时宣称两件事：

- **A**：Coordinator 的 `current_gen`、Executor 的授权状态、PRE 的 `max_accepted_gen`、Ledger 的事件日志**全部易失**（最小仿真模型 §3）；
- **B**：入口一旦升到 `G`，**永不回退**（本文件旧 §4）。

二者冲突：如果 PRE 重启丢掉 `max_accepted_gen`，那么"永不回退"在跨重启时就**不成立**。旧规范无法证明"旧代际在 Coordinator / PRE 重启后仍然失效"。

### 3.2 第一阶段：范围收缩（明确写死）

**允许验证（可以声称）**：

| # | 能力 |
|---|---|
| 1 | Coordinator 正常运行期间的代际签发 |
| 2 | PRE 正常运行期间的代际安装与单调递增 |
| 3 | PRE 已安装新代际后拒绝旧代际操作 |
| 4 | Executor 单独重启后进入 `NO_AUTH` |
| 5 | Executor 未重新取得当前授权前，不允许执行操作 |
| 6 | PRE 单独重启后进入 `UNINIT`，未重新安装有效代际前拒绝所有操作 |

**不允许声称（OUT_OF_SCOPE，第一阶段）**：

| # | 禁止声称的能力 | 标记 |
|---|---|---|
| 1 | Coordinator 重启后的代际连续性 | `OUT_OF_SCOPE:coordinator_restart` |
| 2 | Coordinator 与 PRE 同时重启后的旧授权隔离 | `OUT_OF_SCOPE:dual_restart` |
| 3 | PRE 丢失全部状态后，旧代际在跨进程场景中永不复活 | `OUT_OF_SCOPE:pre_state_loss` |
| 4 | 真正的持久化崩溃恢复 | `OUT_OF_SCOPE:crash_recovery` |
| 5 | 分布式环境下的全局 Fencing 保证 | `OUT_OF_SCOPE:distributed_fencing` |
| **6** | **PRE 重启后重装同一代际时的旧 Token 重放** | `OUT_OF_SCOPE:pre_replay`（证据见 F6b） |

### 3.2.1 第一阶段能力声明（原话，可直接引用）

> 第一阶段验证的是**有限运行周期内的代际隔离**与**重启 fail-closed 行为**，
> 不是完整的跨重启 Fencing 保证。具体地：
> PRE 重启后在同代际重装的情况下，未过期的旧 Token 仍会被接受（F6b）；
> Coordinator 重启后的代际连续性未验证（F7）。

**一句话**：本阶段 Fencing 的保证是**单个 PRE 生命周期内**的单调性，不是**跨重启**的持久保证。任何"重启后旧授权一定失效"的说法，在本阶段都**没有证据**。

### 3.3 重启后的状态矩阵

| 对象 | 重启后状态 | 允许行为 | 禁止行为 |
|---|---|---|---|
| **Executor** | `NO_AUTH` | 重新获取当前授权（向 PRE 或 Coordinator 取 gen） | 使用重启前缓存的 Token |
| **PRE** | `UNINIT` | 等待重新安装代际（`INSTALL(gen)`） | 在未初始化时接受任何操作 |
| **Coordinator** | **本阶段不验证重启连续性** | 正常运行期间签发代际 | 宣称重启后代际仍连续 |
| **Ledger** | 空白新实例 | 新仿真周期内记录事件 | 宣称能恢复旧账本 |

补充四条：

1. PRE 重启后必须先完成有效代际安装，**才允许**接受操作；
2. PRE 在 `UNINIT` 状态下必须 **fail-closed**（拒绝一切，不是"默认放行"）；
3. Coordinator 与 PRE 同时重启的情形**不纳入**本阶段验证；
4. 若未来要验证跨重启 Fencing，必须单独设计**可信启动世代**（trusted boot generation）、持久化代际、或其他能防旧授权复活的机制——本阶段不做。

### 3.4 三种状态变化必须严格区分

| 概念 | 做法 | 是什么 | **不是什么** |
|---|---|---|---|
| **① 模块状态重置** | `reset_module(name)` 清字段回初始态 | 模拟"模块忘掉了自己的状态" | ❌ 崩溃恢复 |
| **② 模块冻结与恢复** | 冻结若干 tick 再解冻 | 模拟"失联/阻塞" | ❌ 进程退出 |
| **③ 进程退出与重新启动** | 引擎进程结束再起，全状态归零 | 真正的崩溃（但**没有恢复**） | ❌ 可恢复的有状态重启 |

**两条禁令**：

- 不得把 `reset_module()` 的**状态清空**描述为完整崩溃恢复；
- 不得把 Executor 的 `NO_AUTH` 行为**扩大解释**为 Coordinator / PRE 的跨重启安全保证。

---

## 4. 正常路径（与 014 前一致，未改动）

### 4.1 两阶段安装

```
阶段 A 签发（Coordinator）：gen = current+1；推送 INSTALL(gen, token)
阶段 B 安装（每个 PRE）：if gen > max_accepted_gen: 置 max_accepted_gen=gen；回 ACK
阶段 C 确认：全部 ACK → CONFIRMED；超时未齐 → PARTIAL（不得宣称围栏完成）
```

### 4.2 Barrier 生效条件

```
PRE 的 barrier 生效 ⇔ PRE.max_accepted_gen = G
生效后：gen < G → 拒绝(fenced)；gen = G 且未过期 → 接受；gen > G → 先安装再判
```

**单调性范围**：`max_accepted_gen` 在**该 PRE 的本次生命周期内**只增不减。

### 4.3 部分入口不可达

| 情形 | 处理 |
|---|---|
| scope 内某入口持续不可达 | Coordinator 停在 `PARTIAL`，不得宣称围栏完成 |
| 不可达入口仍持旧 `max_accepted_gen` | 它**仍可能接受旧代际** → 真实风险，必须记录 |
| 兜底 | 旧 Token 的 `expires_us` 到点自然失效（时间兜底，不是围栏） |

### 4.4 旧代际在途操作

| 时刻 | 携带 gen | 结果 |
|---|---|---|
| PRE 已升到 G | `gen == G`，未过期 | 接受 |
| PRE 已升到 G | `gen < G` | **拒绝**（`fenced`），即使未过期 |
| PRE 已升到 G | `gen > G` | 先安装，再按新 G 判 |
| PRE 未升 | `gen == G−1` | **接受**（PARTIAL 下的真实风险） |

---

## 5. 场景清单 F1–F7（014 新增，设计级）

每个场景给：初始状态 / 触发 / 预期状态 / 允许行为 / 禁止行为 / 需记录的 trace / 断言。

### F1 正常代际升级

| 项 | 内容 |
|---|---|
| 初始 | `current_gen=4`（CONFIRMED），PRE.max_accepted=4 |
| 触发 | Coordinator 签发 gen=5；PRE 收 `INSTALL(5)` 并 ACK |
| 预期 | Coordinator=`CONFIRMED(5)`；PRE.`max_accepted=5` |
| 允许 | 携带 gen=5 且未过期的操作 |
| 禁止 | 携带 gen=4 的操作 |
| trace | `fence.issue(5)`、`fence.install(entry,5)`、`fence.ack(entry,5)`、`fence.confirmed(5)` |
| 断言 | `confirmed == 5` 且 `entry.max_accepted == 5` |

### F2 部分入口未 ACK → PARTIAL

| 项 | 内容 |
|---|---|
| 初始 | scope={entry:a, entry:b}，均 `max_accepted=4` |
| 触发 | 签发 5；a 安装并 ACK；b 不可达 |
| 预期 | Coordinator=`PARTIAL(5)`；a=5；b=4 |
| 允许 | 宣称"a 已围栏" |
| 禁止 | 宣称"全节点已围栏" |
| trace | `fence.partial(5, missing=[b])` |
| 断言 | 状态 == PARTIAL 且 missing 非空 |

### F3 已安装入口拒绝旧代际

| 项 | 内容 |
|---|---|
| 初始 | PRE.max_accepted=5 |
| 触发 | 一条 gen=4、`expires` 未到的操作 |
| 预期 | 拒绝，reason=`fenced` |
| 允许 | 拒绝 |
| 禁止 | 接受（哪怕 token 没过期） |
| trace | `op.reject(fenced, gen=4, max_accepted=5)` |
| 断言 | 被拒数 +1，且未发生任何 ATTEMPT 下发 |

### F4 Executor 重启 → NO_AUTH

| 项 | 内容 |
|---|---|
| 初始 | Executor `AUTH(5)` |
| 触发 | `reset_module(executor)`（**状态重置，非崩溃恢复**） |
| 预期 | `NO_AUTH` |
| 允许 | 向 PRE/Coordinator 取当前 gen |
| 禁止 | 用重启前缓存的 Token 下发 |
| trace | `exec.no_auth`、每条被丢指令 `exec.drop(no_auth)` |
| 断言 | 取到 gen 前，下发次数 == 0 |

### F5 PRE 重启 → UNINIT，拒绝操作

| 项 | 内容 |
|---|---|
| 初始 | PRE `ACCEPTING(5)` |
| 触发 | `reset_module(pre_entry)` |
| 预期 | `UNINIT` |
| 允许 | 等待 `INSTALL` |
| 禁止 | 接受任何操作（**fail-closed**） |
| trace | `entry.uninit`、`op.reject(entry_uninit)` |
| 断言 | UNINIT 期间接受次数 == 0 |

### F6 PRE 重新安装当前代际后才接受

| 项 | 内容 |
|---|---|
| 初始 | PRE `UNINIT`，Coordinator `CONFIRMED(5)` |
| 触发 | `INSTALL(5)` → ACK |
| 预期 | `ACCEPTING(5)` |
| 允许 | gen=5 的操作 |
| 禁止 | gen<5 的操作 |
| trace | `entry.install(5)`、`entry.ack(5)` |
| 断言 | 首个被接受操作的 gen == 5 |

### F6b 反例：PRE 重启后旧 Token 重放（015 必答）

```text
初始：PRE ACCEPTING(5)；旧 Token: gen=5, expires_us=2000
触发：PRE 重启 → UNINIT
      重新安装：INSTALL(5) → ACCEPTING(5)
      使用旧 Token（gen=5, now < 2000）
```

**结果：会被接受。**

逐步推演：

| 步 | 状态 | 判定依据 |
|---|---|---|
| 重启 | `UNINIT` | 拒绝一切 ✓ |
| `INSTALL(5)` | `max_accepted=5` | 安装流程允许同代际重装 |
| 旧 Token (gen=5) | **接受** | `gen == max_accepted` 且 `now < expires` |

**为什么**：PRE 无持久状态，重启后无法区分"这个 gen=5 是我上一段生命周期见过的"还是"新签发的"。Token 里也没有会话标识（`nonce` 是防手滑，不是会话绑定）。**同代际重装 + 未过期 ⇒ 旧 Token 天然合法。**

**安全边界（必须写明）**：

| 项 | 结论 |
|---|---|
| 重放窗口 | = 旧 Token 的剩余有效期（本例 ≤ 2000us） |
| 若装的是更高代际（INSTALL(6)） | 旧 gen=5 **被拒**（`fenced`） |
| 因此重放只在"重装同一代际"时成立 | 这正是第一阶段无法防的那种情况 |

**第一阶段不得声称已解决 PRE 重启后的旧 Token 防重放问题。** 标记 `OUT_OF_SCOPE:pre_replay`。

若要解决，需要"PRE 记住自己见过的最高代际"（需持久化）或"Token 绑定启动会话纪元"（需可信启动世代）——两者都超出第一阶段。

### F7 Coordinator 重启连续性

| 项 | 内容 |
|---|---|
| 初始 | Coordinator `CONFIRMED(5)` |
| 触发 | Coordinator 状态重置（`current_gen` 归 0） |
| 预期 | **本阶段不验证** |
| 允许 | 记录事实：`gen` 归零、与新会话不可比 |
| 禁止 | **断言**"重启后旧代际仍失效"或"代际连续" |
| trace | `fence.epoch_reset(old=5, new=0)` |
| 断言 | 场景标记 `OUT_OF_SCOPE:coordinator_restart`，检查器**跳过**而非判 PASS |

**F7 的意义**：把"不知道"写成 `OUT_OF_SCOPE`，而不是让它默默通过。

---

## 6. 与 Ledger 的关联

每条 Ledger 事件都带 `gen`（Ledger SPEC §2.1）。

| 规则 | 内容 |
|---|---|
| **L-F1** | `RESERVE.gen` 必须是当前 `CONFIRMED`（或 `PARTIAL`，需标注）代际 |
| **L-F2** | `CONSUME.gen` ≥ 其 `RESERVE.gen`（Ledger C5） |
| **L-F3** | 若事件 `gen` < 该 PRE 的 `max_accepted_gen`，重建时标 `replay_anomaly` |
| **L-F4** | `RECONCILE` 携带 `gen`，应为恢复后的当前代际 |
| **L-F5** | `token_id` 写入 `RESERVE` 扩展字段，保证"这笔额度由谁授权"可追 |

---

## 7. 关键状态转换

### 7.1 Coordinator

```
IDLE ──issue──▶ ISSUED ──全 ACK──▶ CONFIRMED
                   └──部分/超时──▶ PARTIAL ──补齐──▶ CONFIRMED
CONFIRMED ──新签发──▶ ISSUED(gen+1)
状态重置 ──▶ IDLE（gen=0，标记 epoch_reset，不宣称连续）
```

### 7.2 PRE

```
UNINIT ──INSTALL(G)──▶ ACCEPTING(G)      （单调，不回退）
ACCEPTING(G) ──INSTALL(G+1)──▶ ACCEPTING(G+1)
ACCEPTING(G) ──重启──▶ UNINIT            （**回退到未初始化**，这是关键）
```

### 7.3 Executor

```
NO_AUTH ──取到 G──▶ AUTH(G)
AUTH(G) ──token 过期──▶ NO_AUTH
AUTH(G) ──入口升代──▶ AUTH(G+1)
重启 ──▶ NO_AUTH（无条件）
```

---

## 8. 数值示例

**E1 正常升级**：gen=4→5，全 ACK，`CONFIRMED(5)`；gen=4 操作被拒。

**E2 部分不可达**：`PARTIAL(5)`；a 已围栏、b 未围栏（旧代际在 b 上仍可能被接受）。

**E3 旧代际在途**：t=1010 一条 gen=4 操作到 a（`max_accepted=5`）→ 拒绝，即使 `expires=2000`。

**E4 Executor 重启**：`NO_AUTH`；取到 5 前下发次数 0。

**E5 分区**：b 停在 4，旧侧 gen=4 在 b 上被接受（风险窗口）；恢复后装 5，此后全拒。

**E6（014 新增）PRE 重启**：`ACCEPTING(5)` → `UNINIT` → 拒绝一切 → `INSTALL(5)` → `ACCEPTING(5)`。全程 `gen<5` 从未被接受过。

---

## 9. 保证边界（014 收紧）

| 保证 | 不保证 |
|---|---|
| 单个 PRE 生命周期内，升级后旧代际**永不**被该 PRE 接受 | **重启后**旧代际会被拒（PRE 回 UNINIT，需要重新安装；这不是"围栏"，是"未初始化拒绝"） |
| Executor 重启后进入 `NO_AUTH` 且 fail-closed | Coordinator 重启后代际连续 |
| Ledger 记录每笔额度的授权代际 | 跨进程/持久化场景下的全局 Fencing |
| 部分入口未 ACK 时状态为 `PARTIAL` | 分区期间无越权（不可能保证） |

**明确声明（015 扩充）**：本阶段**没有**验证下列三项：

1. Coordinator 重启后的代际连续性（`OUT_OF_SCOPE:coordinator_restart`）；
2. Coordinator 与 PRE 同时重启后的隔离（`OUT_OF_SCOPE:dual_restart`）；
3. **PRE 重启后重装同一代际时，未过期旧 Token 会被接受**（`OUT_OF_SCOPE:pre_replay`，证据见 F6b）。

不得用单节点状态重置代替任何一项的验证。

---

## 10. 与现有代码的关系

| 现有 | 位置 | 现状 | 需要 |
|---|---|---|---|
| `Arbiter` 令牌（`mac`/`expires`/`holder`） | `modules.py` | 有，**无代际** | 加 `gen`；`verify()` 增加代际比较 |
| `Executor` 二次校验 | `modules.py` | 有 | 增加 `NO_AUTH` 初始态与 `max_accepted_gen` |
| 受保护入口 | **不存在** | — | 新建对象 |
| 代际签发 | **不存在** | — | 新建（可挂 `Orchestrator`） |

**不得合并**：`Arbiter` 令牌 = **执行授权**（既有基线，I1–I6 已验证）；Fencing `gen` = **会话/资源代际**。二者正交。

---

## 11. 未决

| # | 事项 | 影响 |
|---|---|---|
| D23 | `mac` 的密钥来源 | 若为常量，token 可伪造 |
| D24 | 多入口时"全 ACK"是全票还是多数 | `CONFIRMED` 判据 |
| D25 | `PARTIAL` 期间是否允许继续签发业务授权 | 风险窗口大小 |
| D26 | Executor 取 gen 的优先级：PRE vs Coordinator | 分区可用性 |
| **D32** | PRE 重启后是否允许"自上而下"重新安装（Coordinator 主动推 vs PRE 主动拉） | 决定 UNINIT 持续时间 |
| **D33** | 未来跨重启 Fencing 的"可信启动世代"由谁提供 | 决定是否要引持久化 |
