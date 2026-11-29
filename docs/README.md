# HARA 文档索引（对外发布位置）

> ⚠️ **`packages/*.md` 是各轮交付快照**，其中内联的源码片段属于**当时**的版本。
> **当前源码以 `hara_sim/` 为准**；两者不一致时，看 `hara_sim/` 与 `git log`，不要以快照里的代码片段判断现状。
> 版本对照见 [version-consistency-024.md](specs/version-consistency-024.md)。

本目录是**唯一对外发布位置**。本地工作副本在 `01-文档/AI与技术/`，但**以本目录为准**（避免两份漂移）。

## 固定路径（给外部审阅者直接引用）

```
docs/
├── README.md                                   ← 本文件：索引
├── packages/                                   ← 每轮交付总包（一份即完整）
│   └── <轮次>-<日期>.md                         例：011-013-20261129.md
└── specs/                                      ← 单份规格与审计
    ├── engineering-audit.md
    ├── simulation-readiness.md
    ├── open-issues.md
    ├── baseline-freeze.md
    ├── resource-ledger-spec.md
    ├── fencing-spec.md
    ├── minimum-simulation-model.md
    ├── design-conflicts.md
    ├── git-baseline-init.md
    └── resource-management-design-v1.8.md
```

**规则**：每轮交付后新增一个 `packages/<轮次>-<YYYYMMDD>.md`。审阅者只需看最新的 package，不必逐份翻。

## 交付包

| 轮次 | 文件 | 内容 |
|---|---|---|
| 011–013 | [`packages/011-013-20261129.md`](packages/011-013-20261129.md) | 工程审计 · 就绪度 · 未解决问题 · 基线冻结 · Ledger 规格 · Fencing 规格 · 最小仿真模型 · 冲突清单 · Git 初始化（9 份合一，2150 行） |
| **014** | [`packages/014-20261129.md`](packages/014-20261129.md) | **Ledger 幂等协议 + Fencing 重启语义**（5 份合一，1661 行）—— 修订前一份包里的这两份规格，历史版本见 011–013 包 |
| **015** | [`packages/015-20261129.md`](packages/015-20261129.md) | **资源生命周期二分 + 幂等收口 + Fencing 重放边界**（5 份合一，1750 行）—— 修订 014 的语义错误 |
| **016** | [`packages/016-20261129.md`](packages/016-20261129.md) | **Ledger 协议闭合**（4 份合一，1442 行）—— 五桶恒等式、RECONCILE/指纹/UNKNOWN/TRANSFER/REJECTED 全闭合 |
| **017** | [`packages/017-20261129.md`](packages/017-20261129.md) | **不变量修复**（4 份合一，1454 行）—— 第六桶 `transferred_out_total`、三索引重建、指纹只含调用方输入 |
| **018** | [`packages/018-20261129.md`](packages/018-20261129.md) | **C4 溯源闭合 + gen 语义**（4 份合一，1508 行）—— 两种创建来源、两类拒绝 |
| **019** | [`packages/019-20261129.md`](packages/019-20261129.md) | **上下文拒绝重建 + TRANSFER 溯源/代际**（4 份合一，1504 行）—— 三分类拒绝、四条日志、双来源字段、C5a–c |
| **020** | [`packages/020-20261129.md`](packages/020-20261129.md) | **拒绝分类统一 + 事件顺序权威化**（4 份合一，1573 行）—— `ledger_seq`、C14 |
| **021** | [`packages/021-20261129.md`](packages/021-20261129.md) | **C14 原始顺序校验 + Ledger 实施准备**（4 份合一，1660 行）—— 两阶段重建、seq 原子性、D1/D2 决策同步 |
| **022** | [`packages/022-20261129.md`](packages/022-20261129.md) | **Ledger 最小实现与独立测试**（3 份合一，1169 行）—— 65 条测试全过、11 条负控制、50 条回归全绿 |
| **023** | [`packages/023-20261129.md`](packages/023-20261129.md) | **双审计问题合并修复**（3 份合一，1276 行）—— 代际实时校验、归属、负桶、CONTEXT 幂等、101 条测试 |
| **024** | [`specs/version-consistency-024.md`](specs/version-consistency-024.md) | 版本一致性核验（只读取证，非交付包） |
| **025** | [`packages/025-20261129.md`](packages/025-20261129.md) | **重建结果与审计完整性修复**—— 虚假 APPLIED、C4 精确继承、拒绝保留原始 gen、C6 三类、122 条测试 |
| **026** | [`specs/protocol-revision-026.md`](specs/protocol-revision-026.md) | **重建路径归属校验 + 池级负值检查 C2b** —— 173 条测试 |
| **027** | [specs/protocol-revision-027.md](specs/protocol-revision-027.md) | **RECONCILE 重建路径守卫** —— _reconcile_precheck 前置于写入、215 条测试 |
| **028** | [specs/protocol-revision-028.md](specs/protocol-revision-028.md) | **通用失败路径副作用修复**（RELEASE/TRANSFER/MARK_UNKNOWN 前置校验）—— 271 条测试 |
| **029** | [specs/protocol-revision-029.md](specs/protocol-revision-029.md) | **未知事件类型失败副作用修复**（类型白名单前置于有效溯源写入）—— 288 条测试。**当前最新** |

## 规格与审计（单份）

| 文件 | 内容 |
|---|---|
| [engineering-audit.md](specs/engineering-audit.md) | 现有工程只读审计：结构、三个自治核心、Guard 约束、测试与故障能力 |
| [simulation-readiness.md](specs/simulation-readiness.md) | 就绪度：可复用资产、须补能力、推荐最小范围 |
| [open-issues.md](specs/open-issues.md) | 未解决问题 P0/P1/P2（带依据与处理时机） |
| [baseline-freeze.md](specs/baseline-freeze.md) | 基线冻结：哈希清单 + 50 测试 + 32 场景 trace_hash |
| [resource-ledger-spec.md](specs/resource-ledger-spec.md) | Resource Ledger 详细设计 **（014 修订：三 ID 职责 / 一次动作一键 / TRANSFER 原子 / C1–C10）** |
| [fencing-spec.md](specs/fencing-spec.md) | Fencing 详细设计 **（014 修订：范围收缩 / 重启矩阵 / F1–F7）** |
| [minimum-simulation-model.md](specs/minimum-simulation-model.md) | 最小仿真对象模型 **（014 修订：§6.5 范围收缩与 OUT_OF_SCOPE）** |
| [design-conflicts.md](specs/design-conflicts.md) | 设计冲突 **（014 修订：D1–D19 未解决，新增 D30–D33）** |
| [protocol-revision-014.md](specs/protocol-revision-014.md) | **014 协议修订记录**：原始表现 / 前后差异 / 理由 / 未解决边界 / 未实施 |
| [protocol-revision-015.md](specs/protocol-revision-015.md) | **015 协议修订记录**：014 的语义矛盾原文 / 消耗型与占用型 / 案例推演 / C1–C10 映射 / F6b 重放结果 |
| [protocol-revision-016.md](specs/protocol-revision-016.md) | **016 协议修订记录**：015 错公式原文 / 五桶恒等式 / 四组 RECONCILE 案例 / 指纹长度前缀 / REJECTED 重建 / C1–C13 复核 |
| [protocol-revision-017.md](specs/protocol-revision-017.md) | **017 协议修订记录**：016 三处矛盾 / 第六桶 / 三索引 / 字段来源标注 |
| [protocol-revision-018.md](specs/protocol-revision-018.md) | **018 协议修订记录**：C4 与 TRANSFER 矛盾原文 / 两种创建来源 / 四组案例 / gen 与两类拒绝（已被 019 取代） |
| [protocol-revision-019.md](specs/protocol-revision-019.md) | **019 协议修订记录**：拒绝三分类与四条日志 / TRANSFER 双来源字段 / C5a–c / R5–R10 六组测试 |
| [protocol-revision-020.md](specs/protocol-revision-020.md) | **020 协议修订记录**：id_conflict 双重归属原文 / 三类互斥 / ledger_seq 八条规则 / O1–O5、B1–B4 |
| [protocol-revision-021.md](specs/protocol-revision-021.md) | **021 协议修订记录**：C14 排序掩盖问题 / 两阶段重建 / seq 原子分配 / D1 D2 同步 / 文档一致性 |
| [protocol-revision-022.md](specs/protocol-revision-022.md) | **022 协议修订记录**：文档修正 / 实现要点 / 被负控制逼出的 C3a 缺陷 / 迁移接口 |
| [ledger-test-report.md](specs/ledger-test-report.md) | **Ledger 第一阶段测试报告**：65 条明细、11 条负控制、未实现清单 |
| [ledger-test-report-023.md](specs/ledger-test-report-023.md) | **测试报告（023 修复后）**：101 条明细、新增 36 条、回归 50 条 |
| [protocol-revision-023.md](specs/protocol-revision-023.md) | **023 协议修订记录**：双审计问题 / 代际实时校验 / 归属 / 负桶 / CONTEXT 幂等 / 创建 ID |
| [version-consistency-024.md](specs/version-consistency-024.md) | **023 版本一致性核验**：commit/父/分支/status/变更清单/raw 取证/逐项行号 |
| [protocol-revision-025.md](specs/protocol-revision-025.md) | **025 协议修订记录**：虚假 APPLIED / C4 精确继承 / 拒绝原始 gen / C6 三类 / 断言修正 |
| [ledger-test-report-025.md](specs/ledger-test-report-025.md) | **测试报告（025）**：122 条明细、新增 21 条、回归 50 条 |
| [ledger-test-report-027.md](specs/ledger-test-report-027.md) | **测试报告（027）**：215 条、RECONCILE 组 39 条、回归 50 条 |
| [ledger-test-report-028.md](specs/ledger-test-report-028.md) | **测试报告（028）**：271 条、组 25 共 52 条、回归 50 条 |
| [ledger-test-report-029.md](specs/ledger-test-report-029.md) | **测试报告（029）**：288 条、组 26 共 17 条、回归 50 条 |
| [ledger-audit-external-20261129.md](specs/ledger-audit-external-20261129.md) | **外部独立审计原文**（Claude Opus 5.5，审计对象 commit `71b6d11`）：3 个 P0 + 5 个 P1 + 4 个 P2，**缺陷尚未修复** |
| [git-baseline-init.md](specs/git-baseline-init.md) | Git 基线初始化报告（八项输出） |
| [resource-management-design-v1.8.md](specs/resource-management-design-v1.8.md) | 资源管理架构设计 v1.8（前一阶段收口，历史参考） |

## 代码基线

- 分支 `master`，标签 `baseline-pre-ledger`
- 50 条测试全过，32 场景可复现（详见 [baseline-freeze.md](specs/baseline-freeze.md)）

## 未发布内容说明

以下内容**不入库**（见根目录 `.gitignore`）：`runs/`（运行产物）、`dist/`（部署副本）、`viz/.deploy_token`（密钥）。


## 独立审计入口

| 文档 | 说明 |
|---|---|
| [025-INDEPENDENT-AUDIT-BRIEF.md](audits/025-INDEPENDENT-AUDIT-BRIEF.md) | **025 独立审计入口**：审计目标、固定 commit、阅读入口、边界、交付要求。刻意不含既往审查结论，供审计者独立判断 |
