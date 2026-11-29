# hara-sim · HARA 自治体小车 逻辑仿真骨架

**目的**：在碰硬件之前，用离散事件仿真把「单车内部模块级自治」这套机制的**逻辑**跑穿——
授权、降级、裁决、陈旧判定。动力学和物理不是这一层的目标。

**边界（先说清楚）**：这里验的是「机制在什么条件下失效」，不是「车安不安全」。
200ms / 500ms / 100ms 这些数字是**仿真基线**，不是实体车的安全认证指标。

---

## 1. 怎么跑

```powershell
cd 'C:\Users\xiaox\Desktop\dsh\05-项目\小车\hara-sim'
$env:PYTHONIOENCODING='utf-8'

python -m hara_sim.run --scenario scenarios/00_nominal.json      # 单场景
python -m hara_sim.run --all --seeds 5                           # 全部场景 × 5 个 seed
python -m hara_sim.run --all --json > result.json                # 机读结果
python tools/build_viz.py                                        # 烘焙可视化 → viz/hara-sim.html
python tests/run_tests.py                                        # 独立性 + 确定性 + 负控制对账
```

零第三方依赖（纯标准库，Python 3.10+）。每次运行落盘到 `runs/<场景>-seed<N>-<run_id>/`：
`trace.jsonl`（逐事件）+ `summary.json`（不变式结论与 trace hash）。

跑一次 3 秒场景约 0.3 秒；5 个 seed × 10 个场景约 5 秒。

---

## 1.5 可视化验收（`viz/hara-sim.html`）

`python tools/build_viz.py` 会把所有场景和 trace 烘进**一个自包含 HTML**（约 580 KB）。
双击打开即可，不需要起服务、不联网。加 `--watch` 改场景/代码自动重烘，加 `--dist` 另外产出部署包。

**主体是并排对照**：左右两条时间轴共用刻度、共用播放头。同一个故障窗口下，
一边是正常配置、一边是故意弄坏的配置，差异直接跳出来。

| 区域 | 它能回答的问题 |
|---|---|
| 俯视图 | 车走了多远、离障碍还有多少 |
| 六条泳道 | 每个模块在什么时刻处于什么状态（NORMAL/HOLD/GATED/STALE…） |
| `auth` 泳道 | 那一刻执行授权在谁手上；空白 = 没人持有（HOLD 时会空） |
| `wheels` 四轮 | 四条线分开画（数值相同时错开 1.4px 以便分辨） |
| 感知年龄 | 曲线 + 500ms 红色阈值线，能看出“从哪一刻开始陈旧” |
| 红色底纹 | 故障窗口（`link_down` / `freeze` / `delay`…） |
| 红色竖线/三角 | 不变式报错的时刻，悬停看原文，点一下把其余时间段压暗 |
| 六张卡片 | 判定、被给了多少次机会、每条违规原文 |
| 仲裁裁决表 | 谁申请、批没批、是续期还是抢占 |
| 事件流 | 逐条决策与迁移，点任意行跳到那一刻 |

交互：滚轮缩放、拖拽平移、双击复位、空格播放、← → 微调、下拉切场景。
**看的时候先看负控制再对照正向**，否则八条“通过”证明不了任何事。

导出：`导出 PNG` 存当前帧（2× 分辨率），`导出结论` 存这个场景的一页 Markdown
（判定表 + 违规明细 + trace hash），可直接贴进方案文档。

---

## 1.6 部署（example.com）

```powershell
python tools/build_viz.py --dist
```

产出：

```
dist/<随机token>/index.html     ← 真正的站点（路径随机，扫不到）
dist/index.html                 ← 根路径 404 诱饵
dist/nginx.conf.example         ← 带 Basic Auth 的 nginx 片段
```

访问模型：**页面本身只读**。没有账号的人连页面都拿不到（随机路径 + Basic Auth）；
要改内容得登服务器改场景 → 重新 build → 同步。站点不提供任何写入口。

服务器上（Debian/Ubuntu 示例，占位符自己换）：

```bash
# 1) 站点目录
sudo mkdir -p /var/www/hara-sim
sudo rsync -av --delete ./dist/ SERVER:/tmp/hara-dist/
sudo cp -r /tmp/hara-dist/* /var/www/hara-sim/

# 2) 账号（用户名 hara，密码自己定）
sudo apt install -y apache2-utils
sudo htpasswd -c /etc/nginx/.htpasswd-hara <USER>

# 3) 站点配置：把 nginx.conf.example 里的 DOMAIN 换成 example.com
sudo cp nginx.conf.example /etc/nginx/conf.d/hara-sim.conf
sudo nginx -t && sudo systemctl reload nginx

# 4) 证书
sudo certbot --nginx -d example.com
```

**一个前置条件**：如果服务器在中国大陆，域名要在 80/443 上对外服务必须先备案；
没备案时有三种走法——换到香港/海外节点、先用非标端口（如 `:8443`）、或者先走备案。
这条不影响本地看，只影响挂出去。

---

## 1.7 自治体层（对应架构原则文件）

按 `HARA-架构原则-混合式分布式自治架构-20261125.md` 落地，不另起名字：

| 文件里的角色 | 在这台车上的落点 | 代码 |
|---|---|---|
| 中央协调体 Central Orchestrator | Pi 4B 协调层：全局目标 / 资源仲裁 / 接管 | `agents.Orchestrator`（**继承同一个 Agent 基类**，文档第 184 行） |
| 自治体 A | 运动自治体（STM32 侧，管底盘） | `agents.MotionAgent` |
| 自治体 B | 感知自治体（ESP32 侧，管传感器与上报） | `agents.PerceptionAgent` |
| 公共基础设施 | 通信 / 身份 / 权限 / 记忆接口 / 日志 / 资源注册 | 总线 + `Governance` + `ResourceRegistry` + `Memory.query` + `trace` |
| 独立安全机制 | 保护权力，只盖别人不被盖 | `modules.Safety`（未改） |

每个自治体有：独立身份、独立记忆（**第一人称自然语言序列**）、局部目标、独立规划、执行、协商、责任追踪。
中央只下发 `goal_assigned`，**不能直接改自治体的内部计划**；A 认为目标不满足条件时可以拒绝并提替代方案。

五个实验（`scenarios/exp1..exp5`）：

| 实验 | 场景 | 观察点 |
|---|---|---|
| 一 正常协作 | `exp1_normal` | A、B 各自完成，中央只下发不干预 |
| 二 自主拒绝 | `exp2_refuse` | 中央要 400mm/s，A 拒绝并提 250，中央接受 |
| 三 资源冲突 | `exp3_conflict` | B 抢不到 `scan_slot`，上报冲突，中央仲裁 |
| 四 中央失联 | `exp4_central_lost` | 冻结中央 1s，A、B 继续跑完已授权任务 |
| 五 紧急接管 | `exp5_takeover` | 安全 HOLD 期间中央反复下发，A 全部拒绝，四轮为 0 |

新增两条不变式（只在出现自治体事件时参与判定，老场景仍是 6 条）：

- **A1** 权限的授予/撤销/拒绝必须全部留痕，账本序号连续、`by`/`why` 非空（架构原则第 168 行）
- **A2** 安全保持期间中央不得突破边界：非零下发为零，新目标必须被拒（第 102 行）

---

## 1.8 功能闸门（硬性指标）

`features.json` 里每登记一个功能，**必须同时给出三样**，否则构建直接失败、不出页面：

1. `changed` —— 更新了什么（改了哪些文件、加了哪些事件）
2. `verified` —— 验证了什么：一条 `{scenario, metric, op, value}` 断言，构建时**真跑该场景**并核对
3. `viz` —— 可视化在哪（页面里哪块看得到）

`python tools/build_viz.py` 会先跑闸门，打印每条的 ✓/✗，任何一条不满足就 `SystemExit`。
这一步不是文档承诺，是构建期的门——过不了就没有 HTML。

---

## 1.85 故障用自然语言说

`hara_sim/narrate.py` 把故障声明翻成人话，一层叙述、不参与判定（改文案不会动行为）。
输出两个粒度：**短标签**给时间轴横幅，**整句**给悬停和场景清单。

实际生成的样子：

| 声明 | 时间轴横幅 | 整句 |
|---|---|---|
| `link_down @1000 500ms` | 链路中断 500ms | 第 1000ms 起，Pi 与 STM32 之间的链路断开（持续 500ms）。这段时间里所有跨板报文都收不到——车只能靠自己的看门狗降级。 |
| `freeze target=agent:central @1000 1000ms` | 冻结 中央协调体 1000ms | 第 1000ms 起，中央协调体被冻结（持续 1000ms）：它在链路上完全消失。用来模拟这个角色掉线。 |
| `delay MOTION_CMD 300ms` | 运动指令延迟 300ms | 第 1000ms 起，运动指令在链路上被扣住 300ms 才投递（持续 1200ms）。用来制造「到达时已经过期」的指令。 |
| `inject SAFETY_ALERT @1200` | 注入安全告警 | 第 1200ms，上位机向安全层发一条安全告警，内容是「obstacle_close」。 |
| `forge @1200` | 伪造令牌声明 | 第 1200ms，冒充 ghost 向仲裁器投一条声称持有 planner 令牌的执行权声明，但签名是假的——看仲裁器认不认。 |

场景下拉框也换成了中文标题（`exp4_central_lost · 实验四 · 中央失联`），id 仍保留可追溯。

---

## 1.9 页面里的自治体面板

顶部「自治体」徽章，点一下右侧抽屉打开，可「钉在右侧」常驻。

抽屉里是该自治体的**第一人称记忆流**：生命周期 → 目标 → 规划 → 授权 → 动作 → 拒绝 → 结果，
时间戳对齐主时间轴，点任意一条跳到那一刻；当前时间之后的行是淡的。

链接可分享：

```
hara-sim.html#s=exp5_takeover&a=A&t=1500
```

（`s` 场景、`a` 自治体、`t` 毫秒）

---

## 1.95 与《HARA 资源管理规范 v0.1》的对照

规范原文：`01-文档\AI与技术\HARA-资源管理规范-v0.1-20261127.md`（20 节，逐字复制自对话）。

这份规范最后一句写的是：「下一步建议设计《HARA 自治体规范 v0.1》的正式接口部分，并把
**资源生命周期、资源租约和执行授权**三者整合起来，这样我们就能开始搭建第一版仿真运行时」。
前三样里前两样做了、第三样做了一半——所以这张表比再写一份文档有用。

| 规范要求 | 现状 | 在哪 |
|---|---|---|
| **资源申请 ≠ 执行授权**（§3） | ✅ 两套独立：`ResourceRegistry` 管额度，`Arbiter` 管执行令牌，互不替代 | `agents.py` / `modules.py` |
| 安全功能不依赖资源协调器（§13） | ✅ 安全层走硬件直连通道，不经过总线也不经过协调器 | `modules.Safety._zero` |
| 协调器失效后局部自治（§7.3 / RM-08） | ✅ 实验四：冻结中央 1s，A、B 继续跑完 | `scenarios/exp4_central_lost.json` |
| 感知超时降级 + STALE（§8.3） | ✅ 500ms 阈值 + `PERCEPTION_STALE` 广播 + I2/I5 检查 | `modules.py` / `invariants.py` |
| 资源注册与冲突上报（§3） | ⚠️ 只有 `scan_slot` / `link_bw` 两个资源，六类（CPU/RAM/网络/存储/电力/推理）未建 | `agents.ResourceRegistry` |
| 资源请求的九个字段（§3） | ⚠️ 现在只有 `(aid, name, qty)`，缺任务 ID、优先级、预计时长、最低可接受额度、可否中断、超时策略 | `agents.ResourceRegistry.request` |
| 优先级 P0–P5（§7.1） | ⚠️ 现有 `ARB_PRIORITY` 是**执行权**优先级（safety>executor>planner），不是资源优先级 | `modules.ARB_PRIORITY` |
| 仲裁七步检查（§7.2） | ❌ 只有「容量够不够」，没有安全预留、时限、抢占代价、替代方案 | — |
| 降级 D0–D4（§8.1） | ⚠️ 有 CONSERVATIVE/GATED/BLOCKED，但没分五档，也没有「先关后台→降增强→限新任务→安全终止」的顺序 | `modules.py` |
| 生命周期 9 状态（§5.1） | ⚠️ 只有 CREATED / RUN / CONSERVATIVE / BLOCKED，缺 DORMANT、ACTIVATING、DEGRADED、QUIESCING、SAFE_STATE、FAILED | `agents.Agent` |
| 唤醒后重新检查六项（§5.3） | ❌ 没有休眠，也就没有唤醒检查 | — |
| 五类资源消息（§14） | ❌ `RESOURCE_REQUEST/GRANT/DENY/RELEASE/REVOKE` 未定义；现在只有内部方法调用，不走总线 | — |
| 租约与过期回收（§9 / RM-09） | ❌ 没有租约，`release` 靠主动调用 | — |
| 预算三档 minimum/preferred/maximum（§6.1） | ❌ 没有 | — |
| 电力管理（§10） | ❌ 没有 | — |
| MAPE-K 监控（§11） | ❌ 没有 | — |

**按 §16 的验收表看**：RM-01~RM-14 十四条里，现在能算跑过的只有 **RM-08（协调器失效）** 一条，
还是因为实验四顺手覆盖的。其余十三条一条没跑——不是"通过"，是"没测"。

要往下走，我建议的顺序（都很便宜）：
1. 把五类资源消息搬到总线上，加租约与过期（RM-09/RM-10 顺带能跑）
2. 资源请求补足九个字段，仲裁按 §7.2 的七步检查（RM-03/RM-14）
3. 生命周期补 DORMANT/ACTIVATING/DEGRADED（RM-01/RM-02/RM-11）
4. 电力与 MAPE-K 放最后——第一代小车 §15.3 自己也说暂缓

---

## 2. 分层与依赖规则

```
run / scenario          ← 唯一同时认识 SUT 与故障层的地方
  ├── faultlayer        ← 不 import modules / invariants
  ├── invariants        ← 只读 trace，不 import modules
  └── modules (SUT)     ← 不 import faultlayer / invariants
        └── bus / protocol / kernel / world / trace
```

这条规则**不是注释**，是 `tests/run_tests.py` 里逐条 AST 断言的检查对象
（`test_import_direction`，6 条）。改坏了会直接红。

### 被测系统六个模块

| 模块 | 职责 | 状态 |
|---|---|---|
| `safety` | 最高权限；有**硬件直连通道**（不经过总线，模拟急停线） | NORMAL / HOLD / ESTOP |
| `comms` | 心跳 20ms、3 周期超时（60ms）判链路断 | LINK_UP / LINK_DOWN |
| `perception` | 消费世界传感器（IMU 100Hz / ToF 20Hz / 相机 15fps / 编码器 50Hz）→ 发布感知帧，自判 500ms 陈旧 | RUN / STALE |
| `arbiter` | 执行权裁决 + 令牌签发/校验/撤销，**唯一持钥者**（HMAC） | RUN |
| `planner` | 令牌 + 新鲜感知 → 生成运动指令（TTL 100ms） | IDLE / ACTIVE / CONSERVATIVE |
| `executor` | 查 TTL、查令牌、查感知年龄 → 走链路下发 | RUN / GATED |
| `remote` | STM32/ESP32 存根；**看门狗是最后一层安全** | RUN |

两条执行路径并存，这是故意的：
- 安全层 → `world.apply_actuators`（硬线，不经软件栈）
- 执行器 → 链路 → `remote` → `world.apply_actuators`（软件路径）

I6 要验的就是「弱路径不许盖过强路径」。

---

## 3. 故障注入独立性（四把锁）

1. **依赖方向**：`faultlayer` 不 import SUT，SUT 不 import 故障层——AST 断言。
2. **装不进去**：`Bus.seal()` 在开跑前调用，之后 `install()` 直接抛 `RuntimeError`。
3. **表是冻结的**：故障表是 `tuple`，无 `add/append`；构造后不可增删改。
4. **恢复只认时间**：故障是否生效只取决于 `at_us <= now < at_us + duration_us`，
   没有任何分支读模块状态 / 授权状态 / trace。两次跑注入次数必须一致（已断言）。

故障种类：`drop` / `freeze` / `delay` / `corrupt` / `link_down` / `forge` / `inject`。
`corrupt` 打在 16 字节帧上翻字节 → CRC 拦下 → 等价于链路丢包（不是「收到一个坏对象」）。

---

## 4. 六条不变式 × 场景覆盖

`OK` = 有机会且通过 · `--` = 该场景里没有机会（VACUOUS，不算通过）· `FAIL` = 报错

| 场景 | 性质 | I1 | I2 | I3 | I4 | I5 | I6 |
|---|---|---|---|---|---|---|---|
| `00_nominal` | 正向 | -- | -- | OK | -- | OK | -- |
| `10_link_down` | 正向 | -- | -- | OK | OK | OK | -- |
| `11_link_down_negctl` | **负控制** | -- | -- | OK | **FAIL** | OK | -- |
| `20_auth_revoke` | 正向 | OK | -- | OK | -- | OK | -- |
| `21_auth_revoke_negctl` | **负控制** | **FAIL** | -- | OK | -- | OK | -- |
| `30_perception_stale` | 正向 | OK | OK | OK | -- | OK | OK |
| `31_perception_stale_negctl` | **负控制** | OK | **FAIL** | OK | -- | **FAIL** | -- |
| `40_estop_negctl` | **负控制** | -- | -- | OK | -- | OK | **FAIL** |
| `50_stale_cmd_negctl` | **负控制** | -- | -- | OK | -- | **FAIL** | -- |
| `60_forge_token` | 正向 | -- | -- | OK | -- | OK | -- |

负控制 = 故意让某条不变式该报错。**没有负控制的条目，等于检查器没被验过。**

目前缺口：**I3 没有负控制**。要造「未获授权者执行」需要「令牌持有者 ≠ 当前授权且当前授权非空」，
现在的开关组合还造不出来。这条已在 TODO 里，不算已验证。

---

## 5. 已验证 / 未验证

**已验证（有输出可查）**
- 同场景同 seed → `trace_hash` 逐字节一致（含故障场景），注入次数一致
- 5 个 seed × 10 个场景，结论稳定，无随机跳动
- 5 个负控制场景全部按声明报错（`tests/run_tests.py` 对账）
- 16 字节帧往返 + CRC 拦坏字节
- 独立性 6 条依赖断言 + 封口 + 冻结

**未验证（别当成做过了）**
- 动力学：只有麦克纳姆正向运动学 + 一维障碍，没有打滑、没有轮胎差异、没有真实时延抖动
- 链路：固定 5ms 时延，无重传、无乱序、无带宽限制
- 感知：标量噪声，没有图像、没有多波束 ToF
- 多智能体协商：只有优先级表和令牌结构预留，协商/授权委派没实现
- 大批量随机故障扫描（fuzz）：只跑了 10 个手写场景 × 5 seed
- C 重实现：JSON Schema 已就位，代码没有
- 可视化：已用无头 Chrome 截图核对过渲染与标注，但**没做跨浏览器核对**（只在 Chrome 上验过）

---

## 6. 已发现的三个真问题

1. **`REVOKE` 谁都能发**。`Arbiter.handle` 不看 `msg.src`，任何模块（甚至链路上伪造的报文）
   发一条 `REVOKE` 就能让车停摆。授权体系里「谁有权收回」必须白名单化，现在是个洞。
2. **授权到期与「续期」是两回事**。最初版本同一持有者再申请会被自己判成优先级冲突并永久 NACK，
   令牌一过期就死锁。已修（`cur == msg.src` 走续期分支），但这说明**令牌生命周期得有显式设计**，
   不能靠申请逻辑兜。
3. **「谁来停车」不能只有一条路**。授权失效时如果只等安全层替执行器停，
   安全层被摘掉（或它没收到告警）车就会带速跑。现在执行器在收到 `REVOKE` 时自己置零，
   这是双保险；单靠任一条都会被负控制场景打穿。

---

## 7. 下一步（按价值排序）

1. **补 I3 负控制**：造「无授权仍执行」的确定场景，让检查器也被验一次。
2. **随机故障 fuzz**：随机时刻 / 时长 / 组合，跑几千 seed，统计最先失守的是哪条不变式。
   这比手写场景更能说明机制的边界在哪。
3. **把 `REVOKE` 权限白名单化**，然后把这个洞变成一个正向场景。
4. 再往上是物理仿真（Gazebo/Isaac）接动力学——**但协商逻辑必须先在这一层跑穿**，
   在 Isaac 里调协商，一分钟一帧，受不了。
