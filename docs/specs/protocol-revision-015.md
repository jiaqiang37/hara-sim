# HARA 协议修订记录 015

> 日期：2026-11-29
> 范围：资源生命周期语义、幂等协议收口、PRE 重启后的 Token 重放
> 性质：**设计修订，未实施任何代码**。前置包：`docs/packages/014-20261129.md`

---

## 0. 一句话

014 把"消费"和"持有"混成了一个 `held`，导致案例 A 自相矛盾。015 引入**消耗型 / 占用型二分**，重推九个量、六类事件、案例与 C1–C13；同时裁决 D30/D31（幂等键与指纹），并**承认** PRE 同代际重装后旧 Token 会被接受（F6b）。

---

## 1. 014 的问题原文与对应章节

### 1.1 矛盾（014 → 015 必须记录）

014 的两处原文：

| 位置 | 原文 |
|---|---|
| `HARA-RESOURCE-LEDGER-SPEC.md` §1.2 | `held_p = Σ(active reservation.qty) + Σ(consumed 且未释放的 qty)` |
| 同文件 §8 案例 A | `RESERVE 5 → CONSUME 2 → CONSUME 1 → RELEASE 2`，声称"结束 held 归零" |

按 014 自己的定义推：`held = 0（活跃预留）+ 3（已消费）= 3 ≠ 0`。

**结论**：014 的案例与定义互相打架。**不是数字写错，是模型缺一层**。

### 1.2 根因

`held` 被用来同时表达两种互斥的东西：

- "批了但我还没用" → 未用预留
- "我已经花掉了" → 已消费

对**消耗型**资源，花掉的部分**不应该**再算"我持有"；对**占用型**资源，占着不用的部分**应该**算"我持有"，而且还能归还。一个词套两种语义，必然出错。

---

## 2. 015 的修改：资源生命周期二分

### 2.1 两类资源

| | 消耗型 Consumable | 占用型 Occupancy |
|---|---|---|
| 例子 | 一次性执行预算、通信额度、每窗口 CPU | 并发槽位、RAM、持续占用通道 |
| CONSUME 效果 | 花掉：`reserved → consumed`，**永久离开** | 激活：`reserved → occupied`，**仍占用** |
| RELEASE 效果 | 未用预留退回 available | 未用预留或已占用退回 available |
| `held` 构成 | 只有 `reserved` | `reserved + occupied` |
| 守恒式 | `available + reserved + consumed + unknown = capacity` | `available + reserved + occupied + unknown = capacity` |

### 2.2 第一阶段资源归类

| 资源 | 归类 | 理由 | 阶段 |
|---|---|---|---|
| `cpu`（每窗口配额） | 消耗型 | 用掉不回来，窗口重置 | **实现** |
| `bus`（每窗口字节） | 消耗型 | 发出去就没了 | **实现** |
| `ram` | 占用型 | 分配期间一直占着 | 先定义，`NOT_IMPLEMENTED_PHASE1` |
| `slot` | 占用型 | 典型占位 | 同上 |

**不做两本账**：同一套事件、同一本账，只在**派生公式**按 `class` 分支。理由：两本账会重演"启动/运行期两本账"的老问题。

**但语义不许强行统一**：`RELEASE` 必须显式带 `from_bucket`（`reserved` / `occupied`），`CONSUME` 在两类下效果不同且必须写明。

### 2.3 九个量

| 量 | 性质 | 定义 |
|---|---|---|
| `total` | 配置 | 容量 |
| `reserved` | 派生 | 已批未用/未激活 |
| `consumed` | 派生 | 已花掉（仅消耗型），永不回流 |
| `occupied` | 派生 | 已激活占用（仅占用型），可归还 |
| `unknown` | 派生 | 不确定，**仍占容量** |
| `available` | 派生 | `capacity − reserved − consumed − occupied − unknown` |
| `held` | 派生 | 消耗型 `= reserved`；占用型 `= reserved + occupied` |
| `reservation_remaining` | 派生 | 单条预留的剩余量 |
| `reservation_status` | 派生 | `ACTIVE / PARTIALLY_USED / EXHAUSTED / RELEASED / UNKNOWN` |

三条互斥：同一份额度不得同时计入两个状态；`consumed` 永不回 `available`；仍在占用的不得提前释放（占用型须声明 `from_bucket=occupied`）。

---

## 3. 案例重推（数字全部可手算）

`P_n = 80`，初始 `available=80`，其余 0。

### 3.1 历史错误案例（保留）

```text
RESERVE 5 / CONSUME 2 / CONSUME 1 / RELEASE 2
014 声称 held=0；按 014 定义实为 3
```

### 3.2 示例 A（消耗型）

| 步 | 事件 | available | reserved | consumed | held |
|---|---|---|---|---|---|
| 0 | — | 80 | 0 | 0 | 0 |
| 1 | RESERVE 5 | 75 | 5 | 0 | 5 |
| 2 | CONSUME 2 | 75 | 3 | 2 | 3 |
| 3 | CONSUME 1 | 75 | 2 | 3 | 2 |
| 4 | RELEASE(2, from=reserved) | 77 | 0 | 3 | 0 |

终态：消耗 **3**（永不回流）、剩余预留 **0**、可用 **77**、`held` **0**、状态 `RELEASED`。
守恒：`77 + 0 + 3 + 0 = 80` ✓

**与 014 的差别不是数字，是定义**：`consumed` 不算 held、也不回 available，于是"held 归零"与"消费不可逆"同时成立。

### 3.3 示例 B（占用型）

| 步 | 事件 | available | reserved | occupied | held |
|---|---|---|---|---|---|
| 0 | — | 80 | 0 | 0 | 0 |
| 1 | RESERVE 5 | 75 | 5 | 0 | 5 |
| 2 | CONSUME(激活) 3 | 75 | 2 | 3 | 5 |
| 3 | RELEASE(2, from=occupied) | 77 | 2 | 1 | 3 |

终态：预留 2、占用 1、释放 2、`available=77`、`held=3`。
守恒：`77 + 2 + 0 + 1 + 0 = 80` ✓

**对比**：同样三步，消耗型 held=0，占用型 held=3。**这就是为什么一个 held 定义套不了两类。**

### 3.4 示例 C（UNKNOWN + RECONCILE）

| 步 | 事件 | available | reserved | consumed | unknown |
|---|---|---|---|---|---|
| 0 | RESERVE 5 | 75 | 5 | 0 | 0 |
| 1 | CONSUME 2 | 75 | 3 | 2 | 0 |
| 2 | 回执丢失 → MARK_UNKNOWN 3 | 75 | 0 | 2 | 3 |
| 3 | RECONCILE(q=3, confirmed=2) | 76 | 0 | 4 | 0 |

第 3 步：unknown 清空；确认消耗 2；差额 1 回 available。
守恒：`76 + 0 + 4 + 0 = 80` ✓

---

## 4. 事件状态转换表（015 定稿）

| 事件 | 前置状态 | 数量变化 | reservation | 幂等 | 拒绝 | 失败 | trace |
|---|---|---|---|---|---|---|---|
| **RESERVE** | 已注册、qty>0、available≥qty、池资格、gen 有效 | `available−q`，`reserved+q` | 新建 `ACTIVE remaining=q` | 同 op+同指纹 → 返回首次 | 超额/负数/池不符/gen 过期/指纹冲突 | 仅 `REJECTED` | reserve accept/reject, before/after |
| **CONSUME** | `ACTIVE/PARTIALLY_USED`，`q≤remaining` | 消耗型 `reserved−q, consumed+q`；占用型 `reserved−q, occupied+q` | `remaining−q`，状态推进 | 同 op+同指纹 → 不重复 | 超剩余/无预留/gen/指纹 | 仅 `REJECTED` | consume, bucket before/after |
| **RELEASE** | `from_bucket` 必填合法，`q≤该桶中该预留量` | `from_bucket−q`，`available+q` | `remaining−q`；空则 `RELEASED` | 同 op+同指纹 → 不重复 | 缺 from_bucket/非法来源/超量/**从 consumed 释放**/占用未声明 | 仅 `REJECTED` | release, from_bucket, q |
| **TRANSFER** | 源有量、目标余量、同 domain、gen | 源减目标增（单事件双效应），`Σheld` 不变 | 源 `remaining−q`；目标新建 | 同 op+同指纹 → 返回首次 target | 源不足/目标超 max/跨域/指纹 | 仅 `REJECTED`，两侧不变 | transfer, src/tgt res |
| **MARK_UNKNOWN** | 有依据、`q≤来源桶量` | 来源桶−q，`unknown+q` | `status=UNKNOWN` | 同 op+同指纹 → 不重复 | 无依据/超量 | 仅 `REJECTED` | unknown, basis |
| **RECONCILE** | `unknown>0`、`c≤unknown` | `unknown−q`；消耗型 `consumed+c`／占用型 `occupied+c`；差额回 available | `UNKNOWN→ACTIVE/RELEASED` | 同 op+同指纹 → 不重复 | `c>q`/无 unknown | 仅 `REJECTED` | reconcile, q/confirmed/returned |

---

## 5. C1–C10 新旧映射（含新增 C11–C13）

| 旧（014） | 新（015） | 变化 | 数值案例 |
|---|---|---|---|
| C1 池级守恒 | **C1a 消耗型** | `reserved+consumed+unknown ≤ capacity` | 0+3+0=3≤80 ✓ |
| C1 池级守恒 | **C1b 占用型** | `reserved+occupied+unknown ≤ capacity` | 2+1+0=3≤80 ✓ |
| C2 不超卖 | C2 | `available ≥ 0` | 77≥0 ✓ |
| C3 总量恒等 | **C3a / C3b** | 分类型等式 | 77+0+3+0=80 ✓ / 77+2+1+0=80 ✓ |
| C4 可溯源 | C4 | 不变 | 无 RESERVE 的 CONSUME → 红 |
| C5 代际 | C5 | 不变 | 旧 gen 消费 → 红 |
| C6 去重 | **C6'** | 加"不得跨 kind" | 同 op 跨动作 → 红 |
| C7 event_id 唯一 | C7 | 不变 | 复制事件 → 红 |
| C8 生命周期 | C8 | 加 `from_bucket` 链 | 孤儿 RELEASE → 红 |
| C9 转移守恒 | C9 | 不变 | 只加不减 → 红 |
| C10 对账幂等 | C10 | 不变 | 同 unknown 对账两次 → 红 |
| — | **C11 指纹一致** | 新增：同 op 异指纹必须 ID_CONFLICT | I3 若被当幂等 → 红 |
| — | **C12 释放来源合法** | 新增 | 从 consumed 释放 → 红 |
| — | **C13 unknown 不自动回流** | 新增 | 时间推进后 unknown 自减 → 红 |

**旧编号全部保留映射**，历史测试可追溯；没有弱化任何旧条件（C1/C3 拆成更严的两条）。

---

## 6. 幂等协议收口（D30 / D31 裁决）

| 裁决 | 内容 |
|---|---|
| **D30** | 调用方维护 `operation_id` **含 `<n>` 序号**；账本**只校验唯一性**，不替调用方生成意图；重试复用原 ID；新意图必须新 ID |
| **D31** | 同 `operation_id` + **不同参数** → **`ID_CONFLICT`**：不覆盖、不改首次、不产生第二次效果、不当普通重复 |

**命名规范只是约定**（`lease:<req>:consume:<n>`），真正的唯一性保证是**账本侧的 `operation_id + fingerprint` 校验**。

**请求指纹**：

```
fingerprint = SHA256(canonical(event_type, resource, reservation_id, target, qty, from_bucket))
```

不含 `gen` / `at_us` / `event_id`（属于上下文，不属于意图；否则换代后重试会误判冲突）。
规范化：固定字段序、`\x1f` 分隔、缺省写空串、整数无前导零、禁浮点、UTF-8、SHA-256 小写。

### 6.1 七组幂等测试（设计级）

| # | 序列 | 期望 |
|---|---|---|
| I1 | `RESERVE(O1,5)` ×2 | 返回首次 reservation；reserved=5 |
| I2 | `CONSUME(O2,2)` ×2 | consumed=2 |
| I3 | `CONSUME(O2,2)` 后 `CONSUME(O2,3)` | 第二次 `ID_CONFLICT` |
| I4 | `CONSUME(O2,2)` + `CONSUME(O3,1)` | consumed=3（不得误去重） |
| I5 | `TRANSFER(T1,3)` ×2 | 目标不翻倍；Σheld 不变 |
| I6 | `RECONCILE(R1,3,2)` ×2 | 只加一次 |
| I7 | 一条 `REJECTED` 重试 | 返回首次拒绝，不产生第二次效果 |

---

## 7. F6b：PRE 重启后旧 Token 重放（结果：**会被接受**）

| 步 | 状态/结果 | 依据 |
|---|---|---|
| 初始 | `ACCEPTING(5)`，旧 Token `gen=5, expires=2000` | — |
| PRE 重启 | `UNINIT` | 拒绝一切 ✓ |
| `INSTALL(5)` | `max_accepted=5` | 允许同代际重装 |
| 使用旧 Token | **接受** | `gen == max_accepted` 且未过期 |

**原因**：PRE 无持久状态，无法区分"旧签发"与"新签发"；Token 无会话标识。
**边界**：重放窗口 = 旧 Token 剩余有效期；若装的是 `INSTALL(6)`，旧 gen=5 会被拒。
**结论**：`OUT_OF_SCOPE:pre_replay`。第一阶段**不得声称**已解决 PRE 重启后的旧 Token 防重放。

---

## 8. 尚未解决

| # | 事项 | 状态 |
|---|---|---|
| D34 | 消耗型"未用预留到期"：作废还是退回 available | 新增，未决 |
| D35 | 占用型 `RELEASE(from=occupied)` 是否需独立"终止占用"确认 | 新增，未决 |
| D20–D22 | UNKNOWN_TTL / REJECTED 计 hash / 编号体系 | 沿用未决 |
| D1/D2/D6/D9/D17–D19 | 无关本轮 | **仍未触碰**，判断不变 |

---

## 9. 第一阶段明确不提供的保证

| 不提供 | 依据 |
|---|---|
| 跨重启的 Fencing 保证 | F6b / F7 |
| PRE 同代际重装后的旧 Token 防重放 | F6b |
| Coordinator 重启后代际连续性 | F7 |
| 崩溃恢复 / 持久化账本 | Ledger §10 |
| 分布式全局 Fencing | 单节点 |
| 占用型资源的实现 | 仅定义，`NOT_IMPLEMENTED_PHASE1` |

---

## 10. 本轮没有做的事

| 未做 | 证据 |
|---|---|
| 未改源代码 | `hara_sim/**` 零改动 |
| 未改测试 | `tests/` 未动 |
| 未改场景 | `scenarios/` 未动 |
| 未改 `features.json` | 未动 |
| 未改依赖 | 无 `requirements.txt` |
| 未实现 Ledger / Fencing | 全为设计 |
| 未引入持久化 / 数据库 / 共识 | 无 |
| 未顺手解决 D1/D2/D6/D9/D17–D19 | 原样 |

---

## 11. 验收自查（对应指令 §二–§五）

| 要求 | 结果 | 位置 |
|---|---|---|
| 区分消耗型/占用型 | ✅ 二分 + 第一阶段归类 | Ledger §2 |
| 九个量定义清楚 | ✅ 表 + 互斥规则 | Ledger §3 |
| 六类事件逐项转换表 | ✅ 前置/数量/状态/幂等/拒绝/失败/trace | Ledger §4 + 本文 §4 |
| RELEASE 不模糊 | ✅ 强制 `from_bucket` | Ledger §4.3 |
| 案例 A 保留并解释 | ✅ §5.1 | Ledger §5.1 |
| 示例 A/B 完整推演 | ✅ 逐步表 | Ledger §5.2/5.3 |
| UNKNOWN 六种边界 | ✅ 表 + 三条硬规则 | Ledger §6 |
| D30 裁决 | ✅ | 本文 §6 |
| D31 裁决 + 指纹 | ✅ ID_CONFLICT + canonical | 本文 §6 |
| 六组以上幂等测试 | ✅ 七组 I1–I7 | 本文 §6.1 |
| F6 反例 | ✅ 推演"会被接受" | Fencing §F6b |
| 验收范围表 | ✅ 7 行 + 能力声明 | Model §6.6 |
| C1–C10 重推 + 映射 | ✅ 含 C11–C13 | Ledger §8 + 本文 §5 |
