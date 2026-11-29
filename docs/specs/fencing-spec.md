# HARA Fencing 详细设计（SPEC）

> 日期：2026-11-29
> 状态：**设计稿，未实施**。
> 前置事实：现有代码中 `fencing`、`epoch` 命中 **0**（基线冻结文档 §2）。

---

## 0. 一条必须写在前面的禁令

> **Coordinator 生成新代际的 Token ≠ 所有受保护资源入口已完成旧代际隔离。**

这条不是提醒，是本设计的**第一公理**。它决定了两件事：

1. 新代际是**两阶段**的：`ISSUED`（签发）与 `CONFIRMED`（确认安装）；
2. 在确认之前，**不得宣称**"旧授权已被围栏"，只能宣称"新授权已可签发"。

任何把它写成"发新 token 就完成切换"的表述，都是错的。

---

## 1. 三个不同的权威

| 权威 | 拥有什么 | 不拥有什么 |
|---|---|---|
| **Coordinator** | **代际签发权**：决定 `gen` 递增、签发 Token | 不决定某入口是否已安装；不验证本地授权 |
| **Resource Executor** | **本地授权验证权**：判断"我手上这张 token 现在能不能用" | 不签发代际；不维护全局最高代际 |
| **受保护资源入口**（Protected Resource Entry, PRE） | **最高已接受代际的维护权**（barrier owner） | 不签发；不替 Executor 做业务判断 |

**为什么必须三分**：签发权若同时拥有"生效判定权"，就会出现"我签发即生效"的错觉；验证权若与维护权合并，就无法表达"入口拒绝了更高代际"这种情况。

---

## 2. Fencing Token 的结构与作用范围

```python
@dataclass(frozen=True)
class FencingToken:
    token_id: str
    gen: int              # 代际，单调递增
    coordinator_id: str
    scope: tuple[str, ...]  # 作用于哪些资源入口（如 ("entry:wheel", "entry:bus")）
    issued_us: int
    expires_us: int
    nonce: str
    mac: str              # 目前是 HMAC 式占位（见 §9 保证边界）
```

作用范围（**必须窄**）：

| 维度 | 规则 |
|---|---|
| 资源维度 | token 只对 `scope` 内列出的入口有效，跨入口不通用 |
| 时间维度 | `expires_us` 到点即失效，与 `gen` 无关 |
| 权限维度 | 只授权"执行/占用"，**不授权签发新代际** |
| 地域维度 | 第一代单节点，`scope` 全部指向本节点入口 |

---

## 3. 新代际的安装与确认（两阶段）

```
阶段 A：签发（Coordinator）
  gen = current_gen + 1
  写 ISSUE 记录（本地审计）
  向 scope 内所有入口推送 INSTALL(gen, token)

阶段 B：安装（每个入口独立完成）
  入口收到 INSTALL(gen)：
    if gen > max_accepted_gen:
        max_accepted_gen = gen            ← barrier 在此刻对该入口生效
        回 ACK(gen, entry_id, accepted_us)
    else:
        回 REJECT(gen, reason="stale_or_duplicate")

阶段 C：确认（Coordinator）
  收到全部 scope 内入口的 ACK → 记 gen 状态 = CONFIRMED
  若超时未收齐 → 状态 = PARTIAL（**不得宣称已完成围栏**）
```

**三态**：

| 状态 | 含义 | 允许宣称什么 |
|---|---|---|
| `ISSUED` | 已签发，未确认 | "新代际已可下发" |
| `PARTIAL` | 部分入口已装 | "部分入口已围栏，未装入口仍可能接受旧代际" |
| `CONFIRMED` | 全部入口已装 | "在本节点 scope 内已完成代际隔离" |

---

## 4. Fencing Barrier 的生效条件

**barrier 是入口本地的属性，不是全局属性。**

```
入口 E 的 barrier 生效 ⇔ E.max_accepted_gen = G
生效后的行为：
  收到任何携带 gen < G 的操作 → 拒绝（reason="fenced"）
  收到 gen = G 且未过期        → 接受
  收到 gen > G                 → 先执行安装流程（§3 阶段 B），再按新 G 判定
```

**关键**：入口一旦升到 `G`，**永不回退**。这是"旧代际不能复活"的唯一保证。

---

## 5. 部分入口不可达

| 情形 | 处理 |
|---|---|
| scope 内某入口持续不可达 | Coordinator 状态停在 `PARTIAL`，**不得**宣称围栏完成 |
| 不可达入口仍持有旧 `max_accepted_gen` | 它**仍可能接受旧代际操作** → 这是真实风险，必须显式记录 |
| 兜底 | 旧代际 Token 的 `expires_us` 到点自然失效（时间兜底，非围栏） |
| 恢复后 | 不可达入口上线，先执行安装流程，再对账（与 Ledger `RECONCILE` 联动） |

**明确的能力边界**：

- 能做到：**已安装入口**上的旧代际一定被拒；
- 做不到：**未安装入口**上的旧代际被拒（只能靠过期）。

---

## 6. 旧代际在途操作

| 时刻 | 操作携带的 gen | 结果 |
|---|---|---|
| 入口已升到 G | `gen == G`，未过期 | 接受 |
| 入口已升到 G | `gen < G` | **拒绝**（`fenced`），即使未过期 |
| 入口已升到 G | `gen > G` | 先安装，再按新 G 判定 |
| 入口未升（仍在 G−1） | `gen == G−1` | **接受**（这是 PARTIAL 状态下的真实风险） |

**在途操作的定义**：已签发、尚未送达入口的操作。它们不会因为"新代际已签发"而自动失效——这正是第一公理要防的误判。

---

## 7. Executor 重启后的授权恢复

Executor **无持久状态**（与 Ledger 一致）。因此重启后：

```
1. Executor 状态 = NO_AUTH（无任何授权）
2. 向入口查询 current_gen（或向 Coordinator 拉取）
3. 拿到 gen = G 后，才可携带 G 发起操作
4. 在拿到 G 之前：**任何操作都不发**（fail-closed）
5. 若入口不可达且 Coordinator 不可达 → 保持 NO_AUTH，人工介入
```

**不得做的事**：拿"重启前记得的 token"继续用。Executor 不应缓存 token 到可跨进程存活的介质。

---

## 8. 网络分区下的旧授权隔离

```
分区前：gen=5，入口 E 已接受 5
分区：Coordinator 与 E 断开；另一侧 Coordinator 升到 gen=6
分区期间：
  · E 仍接受 gen=5（它没收到 6）
  · 新侧的操作带 gen=6 → E 拒绝（gen>max_accepted，需安装流程，但装不上）
  · 旧侧若还有 gen=5 的操作 → E 接受          ← 风险窗口
恢复：
  · E 收到 INSTALL(6) → max_accepted=6 → gen=5 的操作全部被拒
  · 对账（Ledger RECONCILE）确认分区期间的真实消费
```

**这条必须承认**：分区期间，**旧授权在未升级入口上仍然可用**。围栏只能在"入口能收到新代际"时生效。所以"分区安全"的准确表述是：

> 分区期间旧授权可能仍被未升级入口接受；围栏在入口升级后立即生效，且**永不回退**。

---

## 9. 与 Ledger 的关联

每条 Ledger 事件都带 `gen`（见 Ledger SPEC §2.1）。关联规则：

| 规则 | 内容 |
|---|---|
| **L-F1** | `RESERVE` 的 `gen` 必须是 Coordinator 当前 `CONFIRMED` 或 `ISSUED` 的代际（PARTIAL 需标注） |
| **L-F2** | `CONSUME` 的 `gen` 不得低于其 `RESERVE` 的 `gen`（C5） |
| **L-F3** | 若某事件的 `gen` 小于**该资源入口**的 `max_accepted_gen`，该事件在重建时标记 `replay_anomaly`（说明当时入口本应拒绝它） |
| **L-F4** | `RECONCILE` 必须携带 `gen`，且应为分区恢复后的当前代际 |
| **L-F5** | Token 的 `token_id` 记入 `RESERVE` 事件的 `reason`/扩展字段，便于"这笔额度是谁授权的"可追 |

**这解决了 Fencing 与 Ledger 的接缝**：账本不判断围栏，但它**记录了每笔额度由哪个代际授权**，因此事后可以查出"某笔消费是不是用了已被围栏的授权"。

---

## 10. 关键状态转换（三个对象）

### 10.1 Coordinator 的代际状态

```
IDLE ──issue──▶ ISSUED ──全 ACK──▶ CONFIRMED
                   │                    │
                   └──部分 ACK/超时──▶ PARTIAL ──补齐 ACK──▶ CONFIRMED
CONFIRMED ──issue（新一轮）──▶ ISSUED(gen+1)
```

### 10.2 入口（PRE）的本地状态

```
UNINIT ──INSTALL(G)──▶ ACCEPTING(G)
ACCEPTING(G) ──INSTALL(G+1)──▶ ACCEPTING(G+1)     （单调，不回退）
ACCEPTING(G) ──收到 gen<G 操作──▶ 拒绝（状态不变）
```

### 10.3 Executor 的授权状态

```
NO_AUTH ──取到 gen G──▶ AUTH(G)
AUTH(G) ──token 过期──▶ NO_AUTH
AUTH(G) ──收到 INSTALL(G+1) 或入口升代──▶ AUTH(G+1)
重启 ──▶ NO_AUTH（无条件）
```

---

## 11. 数值示例

**E1 正常升级**
```
gen=4 CONFIRMED，入口 E 的 max_accepted=4
Coordinator 签发 gen=5 → ISSUED
E 收到 INSTALL(5) → max_accepted=5，ACK
全部入口 ACK → CONFIRMED(5)
此后：gen=4 的操作 → 拒（fenced）；gen=5 且未过期 → 接受
```

**E2 部分不可达**
```
scope={entry:a, entry:b}；a 已装 5，b 不可达
状态 = PARTIAL(5)
宣称：a 上旧代际被拒；**b 上旧代际仍可能被接受**（只能等过期）
```

**E3 旧代际在途**
```
t=1000 签发 gen=5；t=1010 一条 gen=4 的操作到达 a
a 的 max_accepted=5 → 拒绝(fenced)，即使该 token 的 expires=2000
```

**E4 Executor 重启**
```
Executor 崩溃重启 → NO_AUTH
未取到 gen 前，Planner 下发的指令一律不发 → trace 记 `no_auth_drop`
取到 gen=5 → AUTH(5)，恢复执行
```

**E5 分区**
```
分区期间 b 停在 4；旧侧 gen=4 的操作在 b 上被接受（风险窗口）
恢复后 b 装 5 → 之后 gen=4 全拒；Ledger RECONCILE 修正 b 侧的真实消费
```

---

## 12. 保证边界（不得夸大）

| 保证 | 不保证 |
|---|---|
| 入口升级后，旧代际**永不**被该入口接受 | 未升级入口上的旧代际会被拒（只能等过期） |
| Executor 重启后**不会**带着旧授权运行 | 重启后立即可用（需先取 gen） |
| Ledger 记录了每笔额度的授权代际 | 代际判断本身（那是入口的职责） |
| 分区恢复后可通过安装+对账收敛 | 分区期间无任何越权（不可能保证） |

---

## 13. 与现有代码的关系

| 现有 | 位置 | 现状 | 本设计需要 |
|---|---|---|---|
| `Arbiter` 令牌（`mac` / `expires` / `holder`） | `modules.py` | **有**，但**无代际** | 加 `gen` 字段；`verify()` 增加代际比较 |
| `Executor` 二次校验 | `modules.py` | **有**（`_on_cmd` + `_on_verify`） | 增加"本地 `max_accepted_gen`"与 `NO_AUTH` 初始态 |
| 受保护资源入口 | **不存在** | — | 新建对象（见最小仿真模型） |
| 代际签发 | **不存在** | — | 新建（可挂在现有 `Orchestrator` 上） |

**注意**：`Arbiter` 令牌体系属既有基线，**不得改其语义**（execution 授权）。Fencing 是**另一层**（资源/会话代际），二者不是同一个东西，不要合并。

---

## 14. 未决

| # | 事项 | 影响 |
|---|---|---|
| D23 | `mac` 的密钥来源（现有 `Arbiter._mac` 用何密钥需核） | 若为常量，则 token 可伪造，Fencing 只防误用不防攻击 |
| D24 | 多入口时"全 ACK"是否要求全票还是多数 | 决定 `CONFIRMED` 的判据 |
| D25 | 分区期间的 `PARTIAL` 状态是否允许继续签发业务授权 | 影响风险窗口大小 |
| D26 | Executor 取 gen 的优先级：入口 vs Coordinator | 决定分区下的可用性 |
