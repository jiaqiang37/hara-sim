# 023 版本一致性核验（024）

> 日期：2026-11-29
> 目的：核实"023 提交包 / Git 提交 / 源码 / 测试"是否同一版本
> 性质：**只读取证**，未修改任何代码、未新增测试

---

## 0. 结论先行

**023 的修复确实已在公开仓库 master 上，且与本地 HEAD 完全一致。**
024 提到"GitHub master 上的 `ledger.py` 仍呈现 022 版本"——**这一点不成立**。实测证据见 §4；最可能的误读来源见 §6。

---

## 1. Git 身份（024 要求 1–4）

| 项 | 值 |
|---|---|
| **023 commit** | `747c1f751e7b3c450b1c18acd93e57238626e9e5` |
| **父 commit** | `50cfdd73a001c3fc82aeb9fe8fa4c27557cd89f2`（= 外部审计原文入库那次） |
| **分支** | `master` |
| **HEAD** | `747c1f751e7b3c450b1c18acd93e57238626e9e5` |
| **`git status --short`** | **空**（工作区干净） |
| **已推送** | ✅ `git ls-remote origin master` → `747c1f751e…  refs/heads/master`；`origin/master` 与本地 HEAD 同一 hash |

```
$ git rev-parse HEAD          → 747c1f751e7b3c450b1c18acd93e57238626e9e5
$ git rev-parse HEAD^         → 50cfdd73a001c3fc82aeb9fe8fa4c27557cd89f2
$ git branch --show-current   → master
$ git status --short          → (空)
$ git rev-parse origin/master → 747c1f751e7b3c450b1c18acd93e57238626e9e5
```

---

## 2. 023 commit 的完整变更清单（024 要求 5）

```
docs/README.md                       |    5 +-
docs/packages/023-20261129.md        | 1276 ++++++++++++++++++++++++
docs/specs/ledger-test-report-023.md |  122 +++
docs/specs/protocol-revision-023.md  |  148 ++++
hara_sim/ledger.py                   | 1507 ++++++++++++++-------------
tests/test_ledger.py                 | 1236 ++++++++++++-------------
6 files changed, 3083 insertions(+), 1211 deletions(-)
```

**未触碰**：`modules.py`、`agents.py`、`risk.py`、`runtime.py`、`run.py`、`scenarios/**`、`features.json`、依赖文件。

---

## 3. 文件链接（024 要求 7）

| 文件 | 固定 commit 链接 |
|---|---|
| `hara_sim/ledger.py` | https://github.com/jiaqiang37/hara-sim/blob/747c1f751e7b3c450b1c18acd93e57238626e9e5/hara_sim/ledger.py |
| `tests/test_ledger.py` | https://github.com/jiaqiang37/hara-sim/blob/747c1f751e7b3c450b1c18acd93e57238626e9e5/tests/test_ledger.py |
| raw（纯文本） | https://raw.githubusercontent.com/jiaqiang37/hara-sim/747c1f751e7b3c450b1c18acd93e57238626e9e5/hara_sim/ledger.py |

---

## 4. 逐项核实：023 声称的修复是否真实存在（024 要求 8）

以下行号均指 `hara_sim/ledger.py`（commit `747c1f7`，798 行）；测试行号指 `tests/test_ledger.py`（735 行）。

| # | 声称 | 实测 | 判定 |
|---|---|---|---|
| 1 | `_guard()` 存在 | `def _guard` 在 **L577**，被 5 类操作调用（`_guard` 全文 6 处命中） | ✅ 真实 |
| 2 | `set_gen()` 禁止回退 | **L791** 抛出 `LedgerError("gen 回退被禁止…")` | ✅ 真实 |
| 3 | `context_fp` 存在 | 定义 **L192**（`Derived` 字段）、写入 **L228**、读取 **L489/L544** | ✅ 真实 |
| 4 | C3d 实现 | **L377** `out.append(("C3d", …))`，逐桶非负 | ✅ 真实 |
| 5 | C5c 实现 | **L442** `out.append(("C5c", …))`，校验目标 `created_gen == TRANSFER.gen` | ✅ 真实 |
| 6 | 重复 `reservation_id` 被阻止 | **L255/L299** 记 `duplicate_creation_id` 并 `return`（不覆盖）；C7 在 **L458** 一并检查 | ✅ 真实 |
| 7 | 重复 `unknown_batch_id` 被阻止 | **L316** 记 `duplicate_unknown_batch_id` 并 `return` | ✅ 真实 |
| 8 | 新增 36 条测试进入实际文件 | 6 个 `test_023_*` 函数：L483 / L534 / L570 / L590 / L612 / L642；运行时 101 条 | ✅ 真实 |

### 4.1 外部视角验证（最硬的一条）

直接抓 GitHub raw，不经本地 git：

```
GET https://raw.githubusercontent.com/jiaqiang37/hara-sim/master/hara_sim/ledger.py
→ HTTP 200，34313 字节
→ "_guard"        出现 6 次
→ "context_fp"    出现 4 次
→ "C3d"           出现 1 次
→ "C5c"           出现 1 次
→ "gen 回退被禁止" 出现 1 次
```

**localhost 与 GitHub 的 blob hash 相同**：`origin/master:hara_sim/ledger.py` = `HEAD:hara_sim/ledger.py` = `b97b07b9f7b6eab5233e60e7369334ae69296c3c`。

---

## 5. 测试执行记录（024 要求 8）

在 **commit `747c1f7`、工作区干净**的状态下实跑：

```
$ python tests\test_ledger.py
======================================================================
共 101 条，失败 0 条

$ python tests\run_tests.py
------------------------------------------------------------
共 50 条，失败 0 条
```

**101 条来自本 commit 的源码**，不是引用了别处的旧结果：`test_ledger.py` 在该 commit 中含 6 个 `test_023_*` 函数、29 条显式 `check("1X.…")` 断言（其余由循环批量生成，故运行时总数 36 条新增）。

---

## 6. 为什么可能会看到"022 版本"

**最可能的原因：看的是 `docs/packages/022-20261129.md`，而不是 `hara_sim/ledger.py`。**

| 事实 | 说明 |
|---|---|
| `docs/packages/*.md` 是**各轮快照**，会把当时的源码片段**内联**进去 | `022-20261129.md` 内确实内联了 022 版 `ledger.py` 片段（含 `_gen_ok` 旧逻辑、`65 条` 字样，实测 7 行命中） |
| GitHub 页面缓存 | 若在 023 推送前打开过文件页，浏览器/服务端可能仍显示旧内容；硬刷新或看 commit 页可排除 |
| 看的是克隆副本的旧状态 | `hara-sim-github` 已于本轮更新到 `747c1f7` |

**判断方法（30 秒）**：在文件页确认顶部的 commit 短 hash 是否为 `747c1f7`；或直接开 §3 的固定 commit 链接。

---

## 7. 提交包是否需要修正

| 检查 | 结果 |
|---|---|
| `023-20261129.md` 是否引用了错误 commit | ❌ 未引用具体 commit（只写"101 条 / 新增 36"） |
| 其中的数字是否与实测一致 | ✅ 101 / 50 / 36 与 §5 一致 |
| 是否把 022 内容写成 023 | ❌ 未发现 |
| 内部对 `71b6d11` 的引用 | ✅ 出现在**外部审计原文**中，那是审计对象的历史 commit，属正确引用 |

**结论**：提交包无需修正。

**但要修一个易误读点**：`docs/packages/*.md` 是快照，容易被当成当前源码。已在 `docs/README.md` 顶部加一行声明（本轮唯一文档改动）。

---

## 8. 本轮没有做的事

| 未做 | 证据 |
|---|---|
| 未修改代码 | `git status` 空；本轮仅新增/调整文档 |
| 未新增测试 | `tests/` 无改动 |
| 未接入 Executor | `run.py` 仍不 import ledger |
| 未触碰 Safety/Arbiter/Fencing/Resilience | 无改动 |
