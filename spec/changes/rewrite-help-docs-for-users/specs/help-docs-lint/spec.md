# Spec Delta: help-docs-lint

## ADDED Requirements

### Requirement: 可读性与读者身份检查

`scripts/docs_lint.py` SHALL 在既有五项检查之后新增第⑥项「可读性与读者身份」，对 `docs/help/` 全部 `.md`（代码围栏与缩进代码块之外）执行以下五条规则，任一命中即违规（输出形态与既有检查一致：文件路径 + 行号 + 规则名 + 命中片段），并随既有 `run_lint` 入口一并被 `tests/test_docs_lint.py` 与收尾自检车道消费：

| 规则 | 判定 | 豁免 |
|---|---|---|
| R1 规范语言 | 词边界匹配 `MUST NOT` / `MUST` / `SHALL` / `SHOULD NOT` / `SHOULD` / `REQUIRED` | 无 |
| R2 源码行号锚 | 反引号内以 `:` 或 `L` 开头紧跟 2–5 位数字的 token（`` `:4126` `` / `` `L4126` ``）；以及 `[\w./-]+\.(py|ts|tsx|js|mjs):\d+` 形态 | 无 |
| R3 内部 SPEC slug | `(add\|remove\|restructure\|expand\|revise\|redesign\|interrupt\|refactor)(-[a-z0-9]+){2,}`（动词前缀 + 至少两段）；`evo-`、`fix-<name>`、`fix-cr-*` 不命中 | 无 |
| R4 私有符号 | 反引号内以 `_` 开头的标识符（`` `_recovery_resume` ``） | `reference/`、`install.md`、`CHANGELOG.md` |
| R5 源码模块路径 | 反引号内以 `core/`、`tests/`、`scripts/` 开头的路径；`bin/` 为用户 CLI 不命中 | `reference/`、`install.md`、`CHANGELOG.md` |

豁免判定以文档相对 `docs/help/` 的路径首段 / 文件名为准。检查器 SHALL 对每条规则提供独立可调用的判定函数（输入行文本与豁免标志，输出命中列表），便于 fixture 用例逐条覆盖。**零违规基线**：检查上线时对全库零违规；任何后续让第⑥项失败的 help 改动必须在同一轮修掉。

#### Scenario: R1 规范语言被捕获
- **WHEN** 样例文档围栏外含「框架 MUST 将停摆归入两类」
- **THEN** 第⑥项报 R1 违规并给出文件、行号与命中片段；围栏内同一文本不报

#### Scenario: R2 行号锚被捕获
- **WHEN** 样例文档含 `` （`:4126` 对 frozen 跳过） `` 或 `core/admin_monitor.py:4126`
- **THEN** 第⑥项报 R2 违规两处；`core/admin_monitor.py`（无行号）不触发 R2

#### Scenario: R3 内部 slug 被捕获而用户 SPEC 名放行
- **WHEN** 样例文档含 `add-freeze-stop-inflight-agents`、`interrupt-recovery-preserve`、`fix-login-retry`、`evo-stale-code`
- **THEN** 仅前两者报 R3 违规；后两者放行

#### Scenario: R4/R5 对查阅面豁免
- **WHEN** `reference/10-artifacts.md` 含 `` `_frozen_hold` `` 与 `core/state_machine.py`，而 `getting-started/03-lifecycle.md` 含同样两处
- **THEN** 仅 03-lifecycle.md 报 R4 与 R5 各一处；10-artifacts.md 零违规

#### Scenario: 用户词汇整体放行
- **WHEN** 样例文档含 `agents.impl_run_budget`、`spec/changes/<name>/`、`.fenix/STATE.md`、`blocked`、`/fenix-new`、`bin/fenix_cli.py`
- **THEN** 第⑥项零违规

#### Scenario: 全库零违规基线
- **WHEN** 在本变更合入后的主树运行 `python3 scripts/docs_lint.py`
- **THEN** 退出码 0；`pytest tests/test_docs_lint.py` 通过，且该文件含覆盖 R1–R5 命中与放行的 fixture 用例

### Requirement: 知识页仓库相对链接放行

既有第 1 项相对链接检查 SHALL 对解析后落在仓库根内且目标存在的 `.md` 目标放行（覆盖 help 指向 `spec/knowledge/` 能力页的仓库相对链接）；解析后越出仓库根或目标不存在的 `.md` 链接仍按违规报告。

#### Scenario: 知识页链接放行与越界仍拦
- **WHEN** 文档含指向仓库内既有知识页的相对 `.md` 链接与指向仓库外不存在路径的相对 `.md` 链接
- **THEN** 前者零违规，后者报链接违规
