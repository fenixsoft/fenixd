# 问题反馈与支持

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

本页说明遇到问题后的求助顺序：先查哪几篇文档、用哪些命令把现场信息准备好，以及去哪里提 issue、要附哪些材料。

## 第一级 查文档

很多问题已经被 FAQ 与参考篇覆盖。按下面的顺序查，通常两三分钟就能定位：

| 你遇到的问题 | 先看哪篇 | 重点看什么 |
|--------------|----------|------------|
| SPEC 卡在 `ready`、反复打回、烧钱快、merge 冲突、验证反复失败 | [故障排查](../runbooks/12-faq.md) | 按「现象 → 根因 → 处置」逐条对照；烧钱快直接看[第 3 条](../runbooks/12-faq.md#3-token-消耗异常) |
| 某个状态是什么意思、谁能回到谁、冻结/解冻怎么恢复 | [生命周期与状态机](../getting-started/03-lifecycle.md) | 各状态详解、完整合法转移表、[冻结与解冻](../getting-started/03-lifecycle.md#冻结与解冻)、daemon 重启恢复 |
| 日志在哪、哪份日志记什么、怎么读 | [日志体系](../reference/11-logs.md) | 总览、各类日志的用途、[排障入口速查](../reference/11-logs.md#排障入口速查) |
| 某个文件（STATE、run 记录、报告、截图）在哪 | [文件与数据地图](../reference/10-artifacts.md) | 项目根目录、STATE 字段解释、[出问题去哪查对照表](../reference/10-artifacts.md#出问题去哪查对照表) |
| 某个配置键什么意思、默认值多少、改了何时生效 | [配置参考](../reference/09-config.md) | 常用键速查、全键分组表、模板值与代码缺省不一致 |
| 某个 `/fenix-*` 命令或运维子命令怎么用 | [CLI 操作手册](../reference/04-cli.md) | 8 个 `/fenix-*` skill 的用途与产出、`bin/` 辅助脚本 |
| 界面上的面板、按钮、提示分别是什么 | [Dashboard 操作手册](../guides/08-dashboard.md) | 五页逐面板、SPEC 详情页、[帮助页](../guides/08-dashboard.md#帮助页) |
| 服务部署、自更新、升级迁移 | [自动更新排障](13-self-update.md)、[升级与迁移](19-upgrade-migration.md)；完整部署手册在仓库 `docs/install.md` | 按场景对应的阶段检查清单与回退步骤 |

小技巧：帮助中心支持站内搜索与按分组目录跳转（见 [Dashboard 操作手册 · 帮助页自身用法](../guides/08-dashboard.md#帮助页)），输入报错关键词或配置键名通常能直接命中对应小节。

## 第二级 自查

在向同事、项目维护者或 issue 提问之前，先把下面几项自查做完。多数问题在自查阶段就已经能定位；即使没有定位，这些材料也能让对方不必追问你的项目、SPEC 与 run。

### 看整体与单个 SPEC 的状态

| 入口 | 看什么 |
|------|--------|
| `/fenix-status` | 在 Claude Code 会话中运行，输出一句话总判、各 SPEC 状态与活跃明细、daemon 与告警摘要。先确认 daemon 是否在运行、有没有 `blocked` / 冻结、预算是否接近上限 |
| `/fenix-process <spec-name>` | 查看指定 SPEC 的详细进展，包含 tasks.md 进度、尝试预算、验证结论、运行历史、成本与时间轴 |
| Dashboard | 概览页看全局；项目页点进 SPEC 详情页看「运行时间轴」「场景结果」「Bug 列表」「失败截图」「Hook」等页签；运维记录页看告警的证据与处置记录 |

### 直接查看状态文件与日志

以下命令都在项目根目录执行；把 `<spec-name>` 换成你的 SPEC 名，`<run-file>` 换成上一步找到的文件名。Windows 环境可以把 `tail -n 100 <文件>` 换成 `Get-Content -Tail 100 <文件>`。

```bash
# 1. 查看 STATE.md 中该 SPEC 的整段条目（status / error / frozen / 预算计数等）
grep -n -A 40 '^### <spec-name>' .fenix/STATE.md

# 2. 找到该 SPEC 最近的 run 记录（终态 run 也可能已移到 archive/）
ls -t .fenix/runs/*<spec-name>*.jsonl 2>/dev/null | head -n 5
ls -t .fenix/runs/archive/*<spec-name>*.jsonl 2>/dev/null | head -n 5

# 3. 看该 run 的最后若干条事件
tail -n 30 .fenix/runs/<run-file>.jsonl

# 4. 看 daemon 主日志尾部（结构化日志，时间为 UTC；更早的轮转文件在同目录）
tail -n 100 .fenix/logs/fenix-harness.log

# 5. daemon 反复重启或起不来时，再看 supervisor 生命周期日志
tail -n 100 .fenix/logs/supervisor.log
```

### 要附上的三类核心信息

| 信息 | 从哪里拿 | 怎么给 |
|------|----------|--------|
| **STATE 条目** | `.fenix/STATE.md` 中 `### <spec-name>` 那一段 | 整段复制（保留 `status`、`error`、`frozen`、`priority`、run 引用、预算与 token 计数等字段） |
| **run jsonl 路径** | `.fenix/runs/`（或 `.fenix/runs/archive/`）里最近一条相关记录 | 给出相对项目根的路径，并附终态行或最后 20–30 条事件；`impl-` / `verify-` / `planner-` 等前缀含义见[日志体系 · 命名规则](../reference/11-logs.md#命名规则) |
| **daemon 日志尾** | `.fenix/logs/fenix-harness.log`；重启类问题加 `.fenix/logs/supervisor.log` | 只贴故障时间前后约 50–100 行，不要只写「日志报错了」 |

补充信息会让定位更快：问题发生的本地时间或 UTC 时间点（日志时间戳是 UTC）、Dashboard 上的告警 ID 与信号类型、相关截图或场景报告路径（`.fenix/verify-progress/<spec>/`），以及 `/fenix-status` 与 `/fenix-process <spec-name>` 的完整输出。

> 隐私提醒：`.fenix/runs/*.jsonl` 与日志可能包含仓库代码片段、路径与命令输出；对外发送前先脱敏 API Key、网关地址、内网域名与敏感业务内容。完整敏感面清单见[安全与隐私](../guides/17-safety-privacy.md#数据落盘位置与敏感面)。

## 第三级 提交 issue

当文档与自查都无法解释，或者你确认遇到了框架缺陷、文档错误、希望新增功能时，到框架仓库的 GitHub Issues 提交。反馈渠道是 [fenixsoft/fenix-harness Issues](https://github.com/fenixsoft/fenix-harness/issues)（仓库 `fenixsoft/fenix-harness`，与仓库根 README 的「贡献」节口径一致）。功能建议同样可以开 issue 说明想法；框架自身的演进也走同一闭环，也可以在框架仓库的会话里直接用 `/fenix-new` 立项。

提交时请按下面的清单写清楚。能附的材料尽量附：

| 项 | 写什么 |
|----|--------|
| 期望行为 | 你期望系统做什么 |
| 实际行为 | 实际发生了什么，包括报错文案、告警类型、现象持续时间或复现频率 |
| SPEC 名 | 完整的 `<spec-name>`（如 `fix-login-retry`），以及它是否已归档 |
| 状态 | STATE 里的 `status`、是否 `frozen`、`error` 摘要与当前阶段 |
| 复现步骤 | 从哪个命令或 Dashboard 操作开始、按什么顺序操作、在哪一步出错 |
| 已查过的文档与日志 | 看过哪些帮助页、运行过哪些自查命令、关键日志或 run 文件路径 |
| 环境信息（可选） | 框架版本（框架根 `VERSION` 或 `/fenix-status` 输出）、操作系统、`agent.harness`（`claude` 或 `dsh`）、模型与 Provider（脱敏后） |

可以直接复制下面的模板：

````markdown
### 期望行为

### 实际行为

### SPEC 名

### 状态
- status：
- frozen：
- error 摘要：

### 复现步骤
1.
2.

### 已查过的文档与日志
- 文档：
- 自查命令：`/fenix-status`、`/fenix-process <spec-name>`
- STATE 条目：
- run jsonl 路径：
- daemon 日志尾：

### 环境（可选）
- 框架版本：
- 操作系统：
- harness / 模型通道：
````

提交前再核对一次：链接与日志片段已脱敏；大文件不要整份上传，给出相对路径与相关尾部即可。文档写错或缺失也同样是 issue，写清文档路径、小节标题与你认为不一致的地方即可。

## 相关文档

- [故障排查](../runbooks/12-faq.md) — 现象→根因→处置的常用手册
- [日志体系](../reference/11-logs.md) — 日志位置、格式、行类型与排障入口
- [生命周期与状态机](../getting-started/03-lifecycle.md) — 读懂 STATE 状态与冻结/恢复
- [文件与数据地图](../reference/10-artifacts.md) — 所有产物与文件的定位地图
- [Dashboard 操作手册](../guides/08-dashboard.md) — 界面自查入口
- [安全与隐私](../guides/17-safety-privacy.md) — 提交材料前的脱敏边界
