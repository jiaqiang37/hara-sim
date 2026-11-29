# HARA 现有工程审计（只读）

> 日期：2026-11-29
> 审计方式：只读检查。未修改任何源代码、配置、测试、场景、features 文件。
> 审计对象：`C:\Users\xiaox\Desktop\dsh\05-项目\小车\hara-sim\`
> 代码基线：Python 3.12.10；无 `requirements.txt`（纯标准库）

---

## 0. 结论先行

| 判断 | 依据 |
|---|---|
| **单车控制链路是真的，且经负控制验证过** | 7 个模块 + Executor 二次校验 + Arbiter 令牌校验，50 条测试全 PASS |
| **三个"自治核心"里，只有 Resource Ledger 的雏形存在，且不是账本** | `ResourceRegistry` 只是容量计数器；无保留/消费/对账/UNKNOWN |
| **Resilience 不存在** | 无故障检测的主体（检测逻辑散在 Safety/Comms）、无隔离、无接管；`faultlayer` 是注入器不是恢复器 |
| **Fencing 完全不存在** | `fencing` / `epoch` 在全部 `.py` 中命中 0 |
| **资源治理与执行链是两套，没有接上** | `risk.py` 的 lease 从未被 `modules.py` 查询；Executor 只验令牌，不验租约 |
| **故障注入缺四类** | 无 duplicate / reorder / partition / crash-restart |

**一句话**：现有工程是**一台车的安全控制仿真**，不是**分布式自治系统的仿真**。要往后者走，缺的不是打磨，是三个核心组件和故障模型的一半。

---

## 1. 工程结构

### 1.1 目录

```
hara-sim/
├── hara_sim/          16 个 .py，约 3.0k 行（仿真内核 + 模块 + 治理）
├── scenarios/         32 个场景 JSON
├── tests/             run_tests.py（单文件，50 条断言）
├── tools/             build_viz.py（可视化构建 + 功能闸门）、run_llm_probe.py
├── viz/               template.html + hara-sim.html（生成的单文件页面）
├── dist/              带 token 的部署副本
├── runs/              历次运行产物（含 llm-agent-* 原始响应）
└── n8n/               webhook 工作流 + 回调服务 + 部署包
```

### 1.2 模块与真实职责

| 文件 | 行数 | 实际职责 | 性质 |
|---|---|---|---|
| `kernel.py` | 99 | 离散事件内核，整数微秒，`(vt_us, seq)` 定序 | 真实实现 |
| `bus.py` | 93 | 消息总线、按名订阅、中间件链、`seal()` | 真实实现 |
| `protocol.py` | 168 | 16 字节帧、CRC16、消息类型常量 | 真实实现 |
| `world.py` | 120 | 车体运动学、四路传感器、执行器落地 | 真实实现 |
| `trace.py` | 120 | 事件记录、`decision()`、trace 哈希 | 真实实现 |
| `modules.py` | 607 | 7 个被测模块（见 §2） | 真实实现 |
| `faultlayer.py` | 197 | 故障注入：7 类、时间窗、AST 独立性锁 | 真实实现（**注入器**） |
| `invariants.py` | 452 | 10 个检查器（I1–I6 / A1 / A2 / B1 / R1） | 真实实现 |
| `agents.py` | 474 | Identity / Memory / Goal / Governance / ResourceRegistry / Agent 及三个具体自治体 | 真实实现（**自治体是实验骨架**） |
| `runtime.py` | 199 | Budget、BootAllocator、RoleAgent（8 自治体的启动分配） | 真实实现 |
| `risk.py` | 267 | Request / Lease / RiskAssessor / LeaseManager | 真实实现（**与执行链未连接**） |
| `run.py` | 261 | 场景装配、运行入口、结果汇总 | 真实实现 |
| `scenario.py` | 48 | 场景 JSON 加载 | 真实实现 |
| `narrate.py` | 126 | 故障自然语言化 | 真实实现 |
| `llm_agent.py` | 129 | LLMMotionAgent：把运动决策换成外部模型调用 | 真实实现（**非本审计者编写**） |
| `__init__.py` | 9 | 导出 | — |

### 1.3 依赖方向（已由测试锁定）

```
kernel ← bus ← modules        （SUT）
invariants 只读 trace，不 import modules
faultlayer 不 import modules，不 import invariants
```

`tests/run_tests.py` 的 `test_import_direction()` 用 AST 断言了 6 条禁止边，**这是现有工程最硬的一条工程约束**，且被测试守住。

### 1.4 运行入口与数据流

```
run.py: main(--scenario --seed --out)
  → scenario.load()
  → Engine / Bus / World / Trace
  → modules 装配（Safety, Comms, Perception, Arbiter, Planner, Executor, Remote）
  → faultlayer.install()（按时间窗注入）
  → [可选] runtime.build_runtime()（8 自治体 + 启动分配）
  → [可选] risk.LeaseManager（运行期申请）
  → engine.run_until(duration)
  → invariants.check_all(records) → verdict / failed / vacuous
```

消息流（单车链路）：

```
Perception ─感知─▶ Planner ─MOTION_CMD+token─▶ Executor ─VERIFY_REQ─▶ Arbiter
                                                ◀──VERIFY_RSP──┘
                     Executor ─ACTUATOR_SET─▶ Remote ─▶ World.apply_actuators
Safety ────────────────── 直接写 World（硬件直连，不经链路）
```

---

## 2. 三个自治核心审计

### 2.1 Resource Executor（执行自治）

| 项 | 状态 | 证据 |
|---|---|---|
| 是否存在 | **部分存在** | `modules.py` 的 `Executor` 类 |
| 实际执行入口 | `Executor._on_cmd()` → `_on_verify()` → `_forward()` | 读 `modules.py` L589–665 |
| 二次授权检查 | **有，且是真的** | `_on_cmd` 先查 `gated`（安全保持）、`msg.is_stale`（TTL）、`token.expires_us`；再发 `VERIFY_REQ` 给 Arbiter；`_on_verify` 回来后**再查一次** `gated` 与 `stale` |
| 授权丢失后的自主置零 | **有** | 收到 `REVOKE` 时 `_zero_out()` 主动发零速，不等安全层 |
| 资源预算约束 | **无** | Executor 不查询任何 lease / 预算 / 额度 |
| 执行自治（自己决定做不做） | **弱** | 只做"能不能执行"的判定，不做"该不该执行"的规划；规划在 Planner |

**结论**：作为**安全执行闸门**是合格的；作为**资源受限的执行自治体**不存在——它不知道自己的资源额度。

### 2.2 Resilience（故障检测、隔离、恢复自治）

| 项 | 状态 | 证据 |
|---|---|---|
| 故障检测 | **分散存在，无主体** | `Safety.on_tick` 检测链路静默并进 HOLD；`Comms` 管心跳；`Perception` 管新鲜度。没有统一的"resilience"模块 |
| 隔离 | **不存在** | `quarantine` / `隔离` 命中 0 |
| 接管 | **只在自治体实验层** | `TakeoverOrchestrator`（`agents.py`）替换中央协调体，属实验场景 |
| 恢复 | **弱** | 链路恢复后 Safety 出 HOLD，但没有"核对状态再恢复"的步骤 |
| 崩溃/重启 | **完全不存在** | 无 crash/restart 故障类型；引擎是单进程内存态，进程结束即全丢 |

**结论**：**Resilience 作为自治核心尚未建立**。现有的是"单模块的自我保护"，不是"系统的故障隔离与恢复"。

### 2.3 Resource Ledger（资源事实记录、预留、消费、对账）

| 项 | 状态 | 证据 |
|---|---|---|
| 账本 | **不存在** | 无 ACL、无 append-only 记录、无版本 |
| 资源记录 | **有雏形** | `agents.py` 的 `ResourceRegistry`：`register / request / release / snapshot`，`Resource.used / free` |
| 预留 | **只在启动分配** | `runtime.BootAllocator` 从 `safety_reserve` 划池，一次性 |
| 消费 | **弱** | `request(qty)` 只判 `free >= qty`，然后 `used += qty` |
| UNKNOWN 状态 | **不存在** | `UNKNOWN` 命中 2 处，均在无关语义 |
| 对账 | **不存在** | `reconcile` 命中 0 |
| 运行期租约 | **有，但与执行链断开** | `risk.LeaseManager`（内存 list）+ `expire()`；`modules.py` 从不查询 |

**已知缺陷（本次实测与历史审计一致）**：

1. `ResourceRegistry.request(qty=-100)` 返回 True 并令 `used=-100` → 可造负数抵账；
2. 跨体转移只加不减（`risk.py` `_grant` 只 append）；
3. 启动分配与运行期租约是两个互不相干的计数器，相加可超容量；
4. 无 UNKNOWN，因此无法表达"我不确定自己有多少"——分布式场景下这是必需的。

**结论**：**Resource Ledger 作为自治核心不存在**，只有两个互不相通的计数器。

---

## 3. Local Safety Guard 相关约束审计

按指令要求的六项逐条核：

| 约束 | 是否存在 | 位置 | 说明 |
|---|---|---|---|
| 授权检查 | **有** | `Arbiter.verify()` | 校验 `mac`（HMAC 式）、`expires`、`holder` 三项 |
| Lease 有效性检查 | **无（执行链）／有（实验层）** | `risk.LeaseManager.expire()` | 执行链完全不查租约；租约只活在 risk 实验里 |
| Fencing Token 检查 | **无** | — | `fencing` / `epoch` 全仓命中 0 |
| 资源预留准入 | **无（执行链）** | `runtime.BootAllocator` 仅启动期 | 运行期执行不做任何额度判断 |
| 执行入口二次授权 | **有** | `Executor._on_cmd` + `_on_verify` | 前置检查 + 仲裁器回执后再检查 |
| 故障冻结与恢复 | **有（冻结）／弱（恢复）** | `Safety._enter_hold` / `_zero` | 冻结可靠；恢复仅"出 HOLD"，无状态核对 |

**不得臆造的部分（明确写在这里）**：

- 现有工程**没有** fencing token 的任何实现；
- 现有工程**没有**"执行前查 lease"的代码路径；
- 现有工程**没有** UNKNOWN 状态、没有隔离区、没有对账；
- `Safety._zero()` 是**硬件直连**（直接写 `world.apply_actuators`），不经总线、不经资源层——这是既有基线，必须保留。

---

## 4. 测试与仿真能力审计

### 4.1 测试

| 项 | 数量 | 说明 |
|---|---|---|
| 测试文件 | 1 个（`tests/run_tests.py`，123 行） | 单文件、无框架依赖 |
| 断言 | **50 条** | 实测 `python tests/run_tests.py` → `共 50 条，失败 0 条` |
| 覆盖类型 | 导入方向 6 条 / 总线封口 1 / 故障表冻结 3 / 帧格式 4 / 确定性 2 / 32 场景正向"不报错" | 场景类断言多为"正向场景不该报错" |
| 单一性 | **无单元测试框架** | 自写 `check(name, cond, detail)` |

### 4.2 不变式检查器（10 个）

```
I1 失去授权后 200ms 内 HOLD          I4 心跳超时按职责降级
I2 关键感知 500ms 未更新→保守        I5 过期状态/指令不得用于决策
I3 执行权冲突按优先级裁决            I6 安全模块最高优先级，不可覆盖
A1 权限授予/撤销/拒绝全留痕           A2 安全保持期中央不得突破
B1 启动分配不超容量/不占预留/降额须标记/按需只给保底/ fail-closed 后归零
R1 资源申请六维度齐全/分级与处理一致/不采信自报/拒绝不得被绕过
```

**覆盖缺口**：**没有任何一条检查器检查"资源守恒"或"账本一致性"**。R1 检查的是"流程是否走对"，不是"账是否平"。

### 4.3 故障注入能力

| 能力 | 状态 | 证据 |
|---|---|---|
| 丢包 `drop` | ✅ | `faultlayer.KIND_DROP` |
| 冻结 `freeze` | ✅ | `KIND_FREEZE`（按 src/dst） |
| 延迟 `delay` | ✅ | `KIND_DELAY` |
| 损坏 `corrupt` | ✅ | `KIND_CORRUPT` |
| 链路断开 `link_down` | ✅ | `KIND_LINK_DOWN` |
| 伪造 `forge` | ✅ | `KIND_FORGE` |
| 注入 `inject` | ✅ | `KIND_INJECT` |
| **重复 duplicate** | ❌ | `KNOWN_KINDS` 无此项 |
| **乱序 reorder** | ❌ | 同上 |
| **分区 partition** | ❌ | 同上（`link_down` 是单向链路，不是分区） |
| **崩溃 crash / 重启 restart** | ❌ | 引擎无进程模型，单进程内存态 |

### 4.4 场景库（32 个）

| 组 | 数量 | 内容 |
|---|---|---|
| 单车安全 | 10 | nominal / link_down / auth_revoke / perception_stale / estop / stale_cmd / forge_token（含 5 个负控制） |
| LLM 自治体 | 4 | baseline / estop / overreach / pressure（**非本审计者编写**） |
| 启动分配 | 3 | boot1 正常 / boot3 压力 / boot5 无安全 |
| 自治体实验 | 5 | exp1–exp5（正常、拒绝、资源冲突、中央失联、接管） |
| 风险与租约 | 10 | risk1–risk10（含限流、审批、伪造、复审、到期） |

**每场景的断言密度极低**：除 risk/boot 组外，多数场景只有一句"正向场景不该报错"。

---

## 5. 主要问题与风险

按"会不会让后续仿真白干"排序：

| # | 问题 | 依据 | 后果 |
|---|---|---|---|
| A1 | **运行期资源治理与执行链完全断开** | `modules.py` 零处引用 `risk` / `lease` / `ResourceRegistry` | 现在跑出来的"资源受控"结论只对实验层成立，对车不成立 |
| A2 | **没有账本，只有两个计数器** | `ResourceRegistry` + `LeaseManager.leases` | 无法表达守恒、无法对账、无法 UNKNOWN |
| A3 | **没有 fencing / epoch** | 全仓 0 命中 | 旧授权在新会话可用（进程内虽不可见，一旦拆分就致命） |
| A4 | **Resilience 无主体** | 检测散在 Safety/Comms/Perception | 故障隔离与恢复无法单独测试 |
| A5 | **故障模型缺一半** | 无 duplicate/reorder/partition/crash | 分布式自治的核心故障（分区、崩溃、重放）无法验证 |
| A6 | **账本类检查器为零** | 10 个检查器无一查守恒 | 账错了也不会红 |
| A7 | **场景断言过松** | 多数只有"不报错" | 通过率不represent质量 |
| A8 | **LLM 自治体未纳入资源治理** | `llm_agent.py` 无资源入口调用 | 外部推理消耗完全在账外 |

---

## 6. 本次审计的边界（没核的，不写结论）

| 未核实项 | 原因 |
|---|---|
| `ResourceRegistry` 负数漏洞是否仍存在 | 本次只读代码，未构造输入实测；历史审计报告称已实测可造负数，本次**未复现** |
| `risk5_transfer` 的总量是否仍重复记账 | 同上，未实测 |
| `llm_agent.py` 与 `70–73` 场景的行为结论 | 非本审计者编写，未逐行核；只核了它不调用资源入口 |
| `n8n/` 与 `dist/` 的功能 | 不在本次范围 |
| 可视化页面渲染是否正确 | 不在本次范围 |
