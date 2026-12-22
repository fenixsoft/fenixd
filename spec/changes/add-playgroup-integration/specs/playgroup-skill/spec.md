# Playgroup Skill — fenix-playgroup 探测式可选技能面

fenix 侧消费 playgroup 工位的 agent 技能面：单文件 SKILL.md，探测命中走统一接口，未命中回退基线车道。设计真相源：`docs/plans/2026-12-02-fenixd-playgroup.md` §8（可选插件契约）。

## ADDED Requirements

### Requirement: SKILL.md 落位与可加载性
Fenix Harness 仓 SHALL 新增 `skills/fenix-playgroup/SKILL.md`，frontmatter（name/description）MUST 可被 skill 目录加载器解析；`install.sh:74-78` 既有软链循环 MUST 无需修改即可将其软链到 `~/.claude/skills/fenix-playgroup`。

#### Scenario: 软链分发零改动
- **WHEN** 用户重跑 install.sh（或按 docs 步骤 ln -sfn 注册）
- **THEN** `~/.claude/skills/fenix-playgroup` 软链指向主树 `skills/fenix-playgroup`，SKILL.md 可被加载

#### Scenario: 人工注册回退步骤有文档
- **WHEN** 软链未建立或需要手工注册
- **THEN** docs/help 指南页含明确的人工步骤（ln -sfn 命令与 install.sh 重跑两种回退）

### Requirement: 探测式语义（命中统一接口 / 未命中回退）
SKILL.md MUST 以探测为第一步：读 `~/.fenix-playgroup/registry.json` + `python3 -m playgroup describe --json`。命中则指引经统一 CLI 接口消费工位（describe/exec/drive 用法、`--dump-dir` 留痕纪律、drive 默认 `--text-only`）；未命中（文件缺失或 `installed:false`）MUST 回退基线车道（win-vm skill 语义）并正常继续，MUST NOT 报错终止。

#### Scenario: 未安装机器回退基线车道
- **WHEN** agent 在未安装 playgroup 的机器调用 fenix-playgroup skill
- **THEN** skill 指引回退 win-vm 基线车道，任务继续执行，无报错终止

#### Scenario: 命中机器走统一接口
- **WHEN** registry 与 describe 双面命中且 win11 healthy
- **THEN** skill 按 SKILL.md 指引经 playgroup CLI（exec/drive）实际操作工位，操作留痕于 JSONL 与 dump-dir

### Requirement: 零硬依赖边界
SKILL.md 与其分发 MUST NOT 要求安装 fenixd-playgroup 仓代码、MUST NOT import 其模块；仅描述既有契约（registry 路径、CLI 命令、JSONL/dump 纪律）与回退指引。skill 自身 MUST 在 playgroup 完全缺席的环境下可加载、可执行回退分支。

#### Scenario: 缺席环境 skill 可加载
- **WHEN** 在 fenixd-playgroup 代码与 registry 均不存在的环境加载 fenix-playgroup skill
- **THEN** skill 正常加载，按回退指引执行，无 import 错误

### Requirement: 凭据与留痕纪律
SKILL.md MUST 遵守项目凭据纪律：一切凭据只进 gitignored `.env`(0600)，MUST NOT 出现在日志、转录、提交信息；指引工位操作的留痕方式（JSONL 自动留痕 + `--dump-dir` 显式落 MCP 原始请求响应）。

#### Scenario: 指引不含凭据明文
- **WHEN** 审查 SKILL.md 内容
- **THEN** 无任何凭据明文或默认密码，凭据相关操作均指向 `.env`(0600) 纪律
