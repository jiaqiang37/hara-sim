# HARA Git 基线初始化报告

> 日期：2026-11-29
> 目录：`C:\Users\xiaox\Desktop\dsh\05-项目\小车\hara-sim\`
> 性质：仅初始化版本管理。**未修改任何源代码、测试、场景、架构文档**。

---

## 1. 初始化前的安全检查

| 检查 | 结果 |
|---|---|
| `hara-sim/.git` 是否存在 | ❌ 不存在（`Test-Path .git` = False） |
| 父目录链上是否有 `.git` | ❌ 无（逐级向上查到 `dsh` 根，均无） |
| 是否有可继承的历史提交 | ❌ 无 |
| 是否覆盖任何已有仓库 | **否**（`git init` 在空目录建立全新仓库） |

**结论**：不存在"已有仓库被重建"的风险。

---

## 2. 交付项（对应指令第 8 条）

| 项 | 值 |
|---|---|
| **当前分支** | `master` |
| **初始提交哈希** | `e4e9807b09bebfcdf79d529935baca50f03254dd`（短：`e4e9807`） |
| **标签指向** | 标签 `baseline-pre-ledger` 为 annotated tag，对象 `7544a74e9378cc0ce526155e823e5905ca4a58ca`，指向提交 `e4e9807` |
| **工作区是否干净** | ✅ **CLEAN**（`git status --porcelain` 输出为空） |
| **跟踪文件数** | 64 |
| **对象库** | 73 个 loose object，`size-pack: 0`（未打包，正常） |

---

## 3. `.gitignore` 内容（全文）

```gitignore
# ============================================================
# HARA hara-sim/.gitignore
# 原则：只排除「可再生成的产物」「本机环境」「密钥」。
#       场景 JSON / 测试 / 配置 / 文档 / 模板 / 页面成品 一律入库。
# ============================================================

# ---- Python ----
__pycache__/
*.py[cod]
*$py.class
.pytest_cache/
.mypy_cache/
.ruff_cache/
*.egg-info/

# ---- 虚拟环境 ----
.venv/
venv/
env/
ENV/

# ---- 运行产物（每次跑都会新增，不入库）----
runs/
*.log

# ---- 临时文件 ----
.tmp_*
*.tmp
*.bak
*.swp
*~

# ---- 密钥 / 部署令牌 ----
viz/.deploy_token
*.token
*.key
*.pem
credentials*
.env
.env.*

# ---- 生成的部署副本（目录名内嵌随机 token，可再生成）----
dist/

# ---- 编辑器 / 系统 ----
.idea/
.vscode/
.DS_Store
Thumbs.db
desktop.ini
```

---

## 4. 被排除的文件及原因

| 模式 | 实际排除的 | 原因 |
|---|---|---|
| `runs/` | 217 个文件 / 5.0 MB | 每次运行新增的运行产物，内容由场景+seed 决定，可再生成 |
| `dist/` | 3 个文件 / 0.8 MB | 部署副本，目录名内嵌随机 token；`tools/build_viz.py` 可重出 |
| `viz/.deploy_token` | 1 个文件 | **密钥**，绝不能入库 |
| `.tmp_*` | `.tmp_app.js`（28.3 KB） | 临时文件（下划线前缀的临时脚本产物） |
| `__pycache__/` | 2 个目录 | Python 字节码缓存 |
| `*.log` | 无（当前不存在） | 运行日志 |

**未被误排除**（已核验在库）：

`scenarios/*.json`（32 个）· `tests/run_tests.py` · `features.json` · `hara_sim/*.py`（16 个）· `viz/template.html` · `viz/hara-sim.html` · `README.md` · `AUDIT-资源管理-20261127.md` · `n8n/**`（7 个）

> **一处需要说明的选择**：`viz/hara-sim.html`（926 KB）是 `tools/build_viz.py` 的**生成物**。按"生成物不入库"的通则应排除，但它是**实际交付给人看的成品**，且重新生成需要 32 个场景全部跑通。因此**选择入库**，理由是"交付物完整性优先于仓库体积"。若日后认为应排除，可加一行 `viz/hara-sim.html`，但那样每次克隆都没有可看的页面。

---

## 5. 待提交文件清单（新增 / 修改 / 删除）

**修改：0 个。删除：0 个。新增：64 个（初始提交，全部为新增）。**

| 目录 | 数量 | 文件 |
|---|---|---|
| `(根)` | 4 | `.gitignore`、`README.md`、`features.json`、`AUDIT-资源管理-20261127.md` |
| `hara_sim/` | 16 | `__init__.py`、`kernel.py`、`bus.py`、`protocol.py`、`world.py`、`trace.py`、`modules.py`、`faultlayer.py`、`invariants.py`、`agents.py`、`runtime.py`、`risk.py`、`run.py`、`scenario.py`、`narrate.py`、`llm_agent.py` |
| `scenarios/` | 32 | `00_nominal`…`risk10_expire`（全量场景，见 `HARA-BASELINE-FREEZE.md` §2.4） |
| `tests/` | 1 | `run_tests.py` |
| `tools/` | 2 | `build_viz.py`、`run_llm_probe.py` |
| `viz/` | 2 | `template.html`、`hara-sim.html` |
| `n8n/` | 7 | `webhook-np01.json`、`callback_server.py`、`_p1.html`、`_p2.html`、`deploy/README.md`、`deploy/docker-compose.yml`、`deploy/nginx-n8n.conf.example` |

**未提交文件清单**：无（工作区 CLEAN；被忽略项见 §4）。

---

## 6. 提交与标签

```
提交：e4e9807  baseline: freeze hara-sim before resource ledger implementation
内容：
  - 50 tests passing, 32 scenarios reproducible (see HARA-BASELINE-FREEZE.md)
  - includes: sim kernel, 7 modules, invariants, faultlayer, agents/runtime/risk
  - excludes: runs/ (artifacts), dist/ (deploy copy), viz/.deploy_token (secret)
  - no source changes in this commit; repo initialised after the fact

标签：baseline-pre-ledger  (annotated)
  → "Pre-Ledger baseline: resource management is still two disconnected counters"
```

---

## 7. 本次额外做的三件事（必须报告）

| 动作 | 为什么 | 可回退性 |
|---|---|---|
| `git config user.name "hara-baseline"` / `user.email "hara-baseline@localhost"` | 本机**无任何 global git 身份**，不设则无法提交 | 仅仓库级配置，删除 `.git` 即消失；未改全局配置 |
| `git config core.autocrlf false` | 提交时出现 40+ 条 "LF will be replaced by CRLF" 警告；开启转换会导致下次检出后工作区变脏 | 仓库级配置，可随时改回 |
| 选择 `viz/hara-sim.html` 入库 | 见 §4 说明 | 后续可用 `git rm --cached` 移除 |

---

## 8. 需要架构负责人注意的三点

1. **`n8n/_p1.html`、`n8n/_p2.html` 已入库**。它们以下划线前缀命名，**疑似临时片段**。本次按"不擅自删除、不擅自排除"原则原样提交，若确认是临时文件，建议：`git rm --cached n8n/_p1.html n8n/_p2.html` 后把 `n8n/_*.html` 加入 `.gitignore`（工作区文件保留）。

2. **`hara_sim/llm_agent.py` 与 `70–73` 场景、`tools/run_llm_probe.py` 非本审计者编写**（2026-11-28 12:33–12:39 出现）。它们已随基线入库，保证基线完整性；但**写者归属仍需裁决**（见 `HARA-未解决问题清单.md` P1-7）。

3. **基线是"事后建立"的**。此提交不包含任何历史演进，因此 `git log` 只有一条记录。它标记的是**当前状态**，不是"从零到现在的过程"。任何"这次改动引入了问题"的判断，只能与 `baseline-pre-ledger` 对比，不能与更早的状态对比。
