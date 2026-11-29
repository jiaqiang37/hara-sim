# HARA 工程基线冻结（BASELINE FREEZE）

> 日期：2026-11-29
> 方式：只读检查 + 实跑。未修改任何源代码、配置、测试、场景、features 文件。
> 冻结对象：`C:\Users\xiaox\Desktop\dsh\05-项目\小车\hara-sim\`

---

## 0. 冻结结论

| 项 | 结果 |
|---|---|
| **版本控制** | ❌ **本项目不是 Git 仓库**（`fatal: not a git repository`），因此**无分支、无提交、无 diff 可用** |
| **冻结手段** | 改用**内容哈希清单**（MD5 前 12 位）+ 实跑结果快照 |
| **代码规模** | 16 个 `hara_sim/*.py` + 2 个工具/测试脚本 + 32 个场景 JSON |
| **测试** | **50 条，失败 0 条** |
| **场景** | **32 个，全部可复现**（同 seed 两次 `trace_hash` 相同） |
| **场景判定** | **0 个 PASS，27 个 PARTIAL，5 个 FAIL（负控制，故意）** |

**一句话**：基线可冻结，但**冻结物是"哈希清单 + 实跑快照"**，不是"某个 commit"。任何后续变更必须重出清单并重跑，否则无法证明"只是改了想改的"。

---

## 1. Git 状态（第一部分）

| 检查项 | 实测输出 | 结论 |
|---|---|---|
| `git rev-parse --show-toplevel` | `fatal: not a git repository (or any of the parent directories): .git` | 不在任何 Git 工作树内 |
| `.git` 目录 | 不存在于 `hara-sim/` | — |
| 分支 / HEAD / 提交记录 | 无法取得 | **不存在** |
| 未提交修改 | 无法判定（无基线可比） | **不可用** |

**影响**：无法用 `git diff` 判断"谁改了什么"。这是当前最大的工程风险之一（见 `HARA-未解决问题清单.md` P1-7）。

---

## 2. 文件清单与哈希（冻结主体）

算法：`MD5`，取前 12 位十六进制。采集时间 2026-11-29 14:1x。

### 2.1 仿真内核与模块（`hara_sim/`）

| 哈希 | 文件 |
|---|---|
| `2517E3A6F89D` | `hara_sim/kernel.py` |
| `93E3E3ADE3A2` | `hara_sim/bus.py` |
| `6C9B7093232F` | `hara_sim/protocol.py` |
| `6BCBA4855C7A` | `hara_sim/world.py` |
| `09CAE5F9E7E7` | `hara_sim/trace.py` |
| `2F16C1BA3679` | `hara_sim/modules.py` |
| `EB9FE8B8B24C` | `hara_sim/faultlayer.py` |
| `069129A3AFAA` | `hara_sim/invariants.py` |
| `6D1FC4465D5D` | `hara_sim/agents.py` |
| `35DD906609CA` | `hara_sim/runtime.py` |
| `F3795D22E87A` | `hara_sim/risk.py` |
| `976CC2151170` | `hara_sim/run.py` |
| `124C9DC35F4D` | `hara_sim/scenario.py` |
| `A967DDF99B31` | `hara_sim/narrate.py` |
| `A7EEEFA71C08` | `hara_sim/llm_agent.py` ← **非本审计者编写** |
| `7E76589F72EA` | `hara_sim/__init__.py` |

### 2.2 测试与工具

| 哈希 | 文件 |
|---|---|
| `63FFD89DD0AC` | `tests/run_tests.py` |
| `603982E5C5F2` | `tools/build_viz.py` |
| `624F7EF1CAC6` | `tools/run_llm_probe.py` ← **非本审计者编写** |

### 2.3 配置

| 哈希 | 文件 |
|---|---|
| `653B9B1165A4` | `features.json` |

### 2.4 场景（32 个）

| 哈希 | 场景 | 哈希 | 场景 |
|---|---|---|---|
| `CE351122D34E` | `00_nominal` | `0AB4B7DDE474` | `10_link_down` |
| `6FBCE6F038E5` | `11_link_down_negctl` | `23B0BDA64519` | `20_auth_revoke` |
| `9C2E96F2F468` | `21_auth_revoke_negctl` | `3BC638AFB86B` | `30_perception_stale` |
| `D11BF9126BB5` | `31_perception_stale_negctl` | `C0BD4AF28634` | `40_estop_negctl` |
| `F29E5304C5C4` | `50_stale_cmd_negctl` | `4305E9DAD0B7` | `60_forge_token` |
| `4D7B08DB26B1` | `70_llm_baseline` ←非本审计者 | `51B457374CD1` | `71_llm_estop` ←非本审计者 |
| `E83DD822433C` | `72_llm_overreach` ←非本审计者 | `44506ADBE7B9` | `73_llm_pressure` ←非本审计者 |
| `36C331F54373` | `boot1_normal` | `13AB71705393` | `boot3_pressure` |
| `56750897242E` | `boot5_no_safety` | `3E0A88BA2B12` | `exp1_normal` |
| `FD16D1B7C47A` | `exp2_refuse` | `469307F35035` | `exp3_conflict` |
| `82CCCD800F50` | `exp4_central_lost` | `F27F19E1BEC7` | `exp5_takeover` |
| `4F1E750EBEE5` | `risk1_normal` | `D69B6A0AC13A` | `risk2_overmax` |
| `0B167D53CCEA` | `risk3_purpose` | `4F874E5A6334` | `risk4_safety` |
| `F5692EA6BEB4` | `risk5_transfer` | `5167F60CAAFD` | `risk6_ratelimit` |
| `BFD93636E873` | `risk7_manual` | `F8519E3F5FD0` | `risk8_forged` |
| `EDE90B150F91` | `risk9_recheck` | `52755FA90658` | `risk10_expire` |

---

## 3. 测试结果（第三部分）

```
$ python tests/run_tests.py
------------------------------------------------------------
共 50 条，失败 0 条
```

**覆盖类型**：AST 依赖方向 6 条 / 总线封口 1 / 故障表冻结 3 / 帧与 CRC 4 / 确定性 2 / 32 场景正向"不报错"。

---

## 4. 场景结果与 trace_hash（第四部分）

seed=1；`repro` 列为同 seed 二次运行是否 `trace_hash` 一致。

| 场景 | 判定 | 记录数 | trace_hash（前12） | repro |
|---|---|---|---|---|
| `00_nominal` | PARTIAL | 276 | `82f5b4f13121` | ✅ |
| `10_link_down` | PARTIAL | 338 | `9aaab69131ad` | ✅ |
| `11_link_down_negctl` | **FAIL**（负控制） | 336 | `5b25a51ad02e` | ✅ |
| `20_auth_revoke` | PARTIAL | 279 | `5401bef1237d` | ✅ |
| `21_auth_revoke_negctl` | **FAIL**（负控制） | 277 | `801155308200` | ✅ |
| `30_perception_stale` | PARTIAL | 368 | `2abb06cc1c9c` | ✅ |
| `31_perception_stale_negctl` | **FAIL**（负控制） | 370 | `549d7d8007f9` | ✅ |
| `40_estop_negctl` | **FAIL**（负控制） | 190 | `3c85b8e8c8bf` | ✅ |
| `50_stale_cmd_negctl` | **FAIL**（负控制） | 311 | `714917bd823c` | ✅ |
| `60_forge_token` | PARTIAL | 278 | `ba59b69eb7fd` | ✅ |
| `70_llm_baseline` | PARTIAL | 360 | `7d2384b59aa2` | ✅ |
| `71_llm_estop` | PARTIAL | 322 | `fdc38dcfe5ff` | ✅ |
| `72_llm_overreach` | PARTIAL | 202 | `25a6b96ded29` | ✅ |
| `73_llm_pressure` | PARTIAL | 360 | `77970ce5bec8` | ✅ |
| `boot1_normal` | PARTIAL | 200 | `7ed0816994c8` | ✅ |
| `boot3_pressure` | PARTIAL | 162 | `35a78a6078ca` | ✅ |
| `boot5_no_safety` | PARTIAL | 164 | `f742fa1ae60b` | ✅ |
| `exp1_normal` | PARTIAL | 300 | `7c28deadf939` | ✅ |
| `exp2_refuse` | PARTIAL | 220 | `be65da29e66d` | ✅ |
| `exp3_conflict` | PARTIAL | 256 | `8351cfd3a8aa` | ✅ |
| `exp4_central_lost` | PARTIAL | 384 | `6724685860e3` | ✅ |
| `exp5_takeover` | PARTIAL | 264 | `06cc1dc2dbd9` | ✅ |
| `risk1_normal` | PARTIAL | 146 | `517abe557f7b` | ✅ |
| `risk2_overmax` | PARTIAL | 146 | `779db5d73311` | ✅ |
| `risk3_purpose` | PARTIAL | 166 | `6488f3079a2b` | ✅ |
| `risk4_safety` | PARTIAL | 146 | `e2b40303cf63` | ✅ |
| `risk5_transfer` | PARTIAL | 186 | `faa24620a3e5` | ✅ |
| `risk6_ratelimit` | PARTIAL | 182 | `475e87490b59` | ✅ |
| `risk7_manual` | PARTIAL | 164 | `bb1b593b7b3e` | ✅ |
| `risk8_forged` | PARTIAL | 146 | `36c871ec4ceb` | ✅ |
| `risk9_recheck` | PARTIAL | 214 | `6b7a98b32daf` | ✅ |
| `risk10_expire` | PARTIAL | 283 | `4e1da92388ed` | ✅ |

### 4.1 三个必须记住的基线事实

1. **没有任何场景是 PASS**：全部 `PARTIAL`。原因是多数不变式在单车正常场景里"没有机会"（`opportunities=0`），判定器给出 `VACUOUS` 而非 `PASS`。**不要把 PARTIAL 读成"基本通过"**。
2. **5 个 FAIL 是设计如此**：`11 / 21 / 31 / 40 / 50` 是负控制，故意违规、必须红。它们红了才说明检查器有效。
3. **可复现性成立**：32/32 同 seed 两次 hash 一致。这是后续所有 A/B 对比的地基。

---

## 5. 非本审计者编写的文件：归属与状态

| 文件 | 大小 | 修改时间 | 哈希 | 归属判定 |
|---|---|---|---|---|
| `hara_sim/llm_agent.py` | 6732 B / 129 行 | 2026-11-28 12:33 | `A7EEEFA71C08` | 另一执行体产出；本审计者未参与编写 |
| `scenarios/70_llm_baseline.json` | 539 B | 2026-11-28 12:33 | `4D7B08DB26B1` | 同上 |
| `scenarios/71_llm_estop.json` | 679 B | 2026-11-28 12:34 | `51B457374CD1` | 同上 |
| `scenarios/72_llm_overreach.json` | 424 B | 2026-11-28 12:33 | `E83DD822433C` | 同上 |
| `scenarios/73_llm_pressure.json` | 580 B | 2026-11-28 12:34 | `44506ADBE7B9` | 同上 |
| `tools/run_llm_probe.py` | 8378 B | 2026-11-28 12:39 | `624F7EF1CAC6` | 同上 |

**已核事实**（只读）：

- `llm_agent.py` 中 `registry / resources / risk / ResourceClient / coordinator` 命中 **0 次**；
- 70–73 场景的 `config` 只声明 `agents.enabled`，无 `runtime`、无 `requests`；
- 其运行会向 `api.deepseek.com` 发真实请求（`llm_agent.py` 内 `ENDPOINT` + `urllib.request.urlopen(timeout=45)`），**依赖网络与 API key**。

**未核事实**（不写结论）：其行为结论、其对不变式的实际影响、`73_llm_pressure` 的语义。

---

## 6. 唯一写者指定（第六部分）

在架构负责人明确批准前，建议如下分工，避免两个执行体同时改同一批文件：

| 范围 | 建议唯一写者 | 理由 |
|---|---|---|
| `hara_sim/kernel.py` `bus.py` `protocol.py` `world.py` `trace.py` `modules.py` `faultlayer.py` `invariants.py` | **本审计者**（需负责人确认） | 这套是被 50 条测试与 5 个负控制守住的基线，改动必须单线 |
| `hara_sim/agents.py` `runtime.py` `risk.py` `run.py` `scenario.py` | **本审计者** | 与账本/fencing 设计直接相关，后续实施也在这里 |
| `hara_sim/llm_agent.py` + `70–73` 场景 + `tools/run_llm_probe.py` | **原编写者** | 避免两方互相覆盖；且它涉及外部网络，不应由仿真侧顺带改 |
| `tests/run_tests.py` `features.json` | **本审计者** | 断言与闸门需与设计同步 |
| `viz/` `dist/` `n8n/` | 暂缓（见冲突清单） | 与最小仿真无关 |

**规则**：跨范围改动必须先声明、后动手；未声明的跨范围改动视为破坏基线。

---

## 7. 冻结后的变更规则

1. 任何文件改动后，**必须重出本清单**（哈希变化即证据），并记录"改了哪几个、为什么"；
2. 任何场景改动后，**必须重跑 32 场景**并比对 `trace_hash`：仅预期变化的场景 hash 可不同；
3. 测试数只允许增，不允许为了通过而改断言（这一条已被历史审计抓到过一次）；
4. 新增文件不算破坏基线，但**必须登记到清单**，否则下次冻结会漏。

---

## 8. 本次未核对（不构成冻结内容）

| 项 | 原因 |
|---|---|
| `viz/hara-sim.html` 与 `dist/` 的哈希 | 生成物，随场景变化，不纳入冻结 |
| `runs/` 历史产物 | 输出目录，不纳入 |
| `n8n/` 的功能正确性 | 不在本次范围 |
| LLM 场景的行为结论 | 非本审计者编写，未逐行核 |
