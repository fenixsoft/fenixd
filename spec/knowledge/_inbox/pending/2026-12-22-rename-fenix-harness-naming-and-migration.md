# 改名 fenixd → fenix-harness：命名口径与本机迁移约定

- 日期：2026-12-22
- 来源：用户直接指令（改名：仓库/目录/代码/文档/spec/website/daemon 注册/DSH 工作区）
- 状态：pending（待回填；建议归入 `codebase-structure` 域，并在 `daemon-runtime` 的 systemd 承载页补一条单元前缀迁移注记）

## 决策（用户定调）

| 对象 | 新名 | 说明 |
| --- | --- | --- |
| GitHub 仓库 / 本地目录 / DSH 工作区 | `fenix-harness` | `fenixsoft/fenixd` → `fenixsoft/fenix-harness`；`fenixsoft/fenixd-website` → `fenixsoft/fenix-website` |
| 品牌 / 散文 | 全称 `Fenix Harness`，缩写 `Fenix` | `Fenixd` 一律不再出现于现行文档与 UI 文案 |
| 环境级标识（硬切，无兼容别名） | `FENIX_HARNESS_*`、`~/.config/fenix-harness/`、`%LOCALAPPDATA%\FenixHarness\bin`、单元前缀 `fenix-harness-`、日志 `fenix-harness.log`、发布资产 `fenix-harness-<v>.*` | 用户明确选择不兼容旧名 |
| **保留**（仅对外改名） | `fenixd.py`、`bin/fenixd_supervisor.py`、`import fenixd`、日志器层级 `"fenixd.*"`/根日志器 `"fenixd"`、组件标签 `component="fenixd"`、Python 标识符（`FenixDaemon`、`_fenixd_mod` 等） | 模块/文件/日志器改名会牵动 self-update 换根与全部托管项目的 `.fenix/fenixd.py` 软链，用户选择不动 |
| 历史不改 | `spec/archive/**`、`docs/plans/**`、`spec/knowledge/_inbox/done/**`、历史 slug（`fenixd-playgroup`、`fenixd-sdk-model-routing`、`fenixd-registry-ignored-false-attribution-loop` 等） | 历史记录保持原貌；`retired_session_name()` 的 `fenixd-{base}-{digest}` 字面量是与退役 tmux 实现逐字同口径的拆链锚点，MUST NOT 改 |

## 现行规则（改名后生效）

- **单元名派生**：`core.systemd_hosting.unit_name_for()` 现为 `fenix-harness-{basename}-{md5(realpath)[:6]}.service`，且函数内先 `expanduser().resolve()` 单源归一（dashboard/fenix_session 传已 resolve 路径、install_*/pal/NSSM 传原始路径，曾各算一名）；`unit_installed()` 把「rc=1 且 stdout/stderr 皆空」判为确定性未安装（systemd 249 的 `list-unit-files` 对无匹配条目返回 1，原 fail-closed 口径让新项目永远装不上）；单元名随项目**绝对路径**变化，目录改名即视为未安装，须经 `install_project_unit()` 重装。旧前缀 `fenixd-*` 单 unit 不再被识别——老机器升级时 MUST 手工 `systemctl disable --now` 旧单元并删除 unit 文件，再 `/fenix-setup` 重装。
- **配置目录**：dashboard 只读 `~/.config/fenix-harness/dashboard.yaml`；老机器升级时手工 `mv ~/.config/fenixd ~/.config/fenix-harness`。
- **发布资产**：`scripts/package.sh` 产出 `fenix-harness-<v>.tar.gz/.zip/.sha256`，`self_update_apply` 期望同一资产名——**老版本安装无法经自动更新升级到改名后的版本**（它只认 `fenixd-<v>.tar.gz`），须手工更新（git pull 或下载制品后 install）。
- **日志文件**：daemon 写 `.fenix/logs/fenix-harness.log`（轮转 `.1–.5`）；dashboard 时间线只读 `fenix-harness*.log`——目录改名迁移时把旧 `fenixd.log*` 改名以保留时间线历史。
- **dsh-plugins 联动**：`release.yml` 仍以 `fenix-released` 事件通知 dsh-plugins，payload 键改为 `fenix_harness_tag`（dsh-plugins 侧未消费该键，零影响）。

## 本机迁移实录（2026-12-22 切换）

- 目录 `/mnt/docker-nvme/root/fenixd` → `/mnt/docker-nvme/root/fenix-harness`，保留兼容软链 `/mnt/docker-nvme/root/fenixd → fenix-harness`（DSH 旧会话 cwd、既有单元、软链在过渡期仍可解析）；`/root` 为 `/mnt/docker-nvme/root` 的别名。
- 8 个托管项目 `.fenix/{core,bin,tests,fenixd.py}`、`.claude/agents/*.md`、`~/.claude/skills/fenix-*` 软链重指新路径；DSH `fenix` profile 的 `link:/root/fenix-harness/dsh-bundle`。
- DSH 工作区只经 HTTP API 改标题（`workspace/rename`），**不可 remove+create**（旧会话会全部变未分组）；registry 路径字符串的修正只能在无会话时离线改 `storages/workspace.json`。

## 代码锚点

- `core/systemd_hosting.py`（unit_name_for / windows_list_services 前缀）
- `core/dashboard/registry.py`（DEFAULT_CONFIG 配置目录）
- `core/self_update.py`（FRAMEWORK_REPO）、`core/self_update_apply.py`（资产名、staging 目录名、NSSM 前缀）
- `scripts/package.sh`、`.github/workflows/release.yml`（资产名）
- 替换脚本与迁移辅助：`.history/rename-fenix-harness/`（不入库）
