## MODIFIED Requirements

### Requirement: 探测式语义（命中统一接口 / 未命中回退）
SKILL.md MUST 以探测为第一步：读 `~/.fenix-playgroup/registry.json` + `python3 -m playgroup describe --json`。命中则指引经统一 CLI 接口消费工位（describe/exec/drive 用法、`--dump-dir` 留痕纪律、drive 默认 `--text-only`），并 MUST 按各端点的 `flavor`（缺字段按 `windows`）给出命令面与边界：`windows` = exec（PowerShell）/ drive / push / kit install / run-visible；`windows-ssh` = exec（PowerShell）与 push，无 drive / run-visible；`linux-ssh` = exec（bash，工作目录 `/workspace`，镜像自带 python3）与 push；`android` = exec（经 adb shell）、`playgroup adb <端点> -- <子命令>`（安装 APK / `input` / `uiautomator` 等）与 push，无 drive / run-visible / kit；对形态不支持的命令 MUST 指明替代路径，MUST NOT 让 agent 盲试。未命中（文件缺失或 `installed:false`）MUST 回退基线车道（win-vm skill 语义）并正常继续，MUST NOT 报错终止。

#### Scenario: 未安装机器回退基线车道
- **WHEN** agent 在未安装 playgroup 的机器调用 fenix-playgroup skill
- **THEN** skill 指引回退 win-vm 基线车道，任务继续执行，无报错终止

#### Scenario: 命中机器走统一接口
- **WHEN** registry 与 describe 双面命中且 win11 healthy
- **THEN** skill 按 SKILL.md 指引经 playgroup CLI（exec/drive）实际操作工位，操作留痕于 JSONL 与 dump-dir

#### Scenario: Linux 端点指引
- **WHEN** agent 依 SKILL.md 操作 `flavor` 为 `linux-ssh` 的端点
- **THEN** 使用 bash 形态的 exec 与 push，不尝试 drive / run-visible

#### Scenario: Android 端点指引
- **WHEN** agent 依 SKILL.md 操作 `flavor` 为 `android` 的端点
- **THEN** 以 `playgroup adb` 子命令完成安装 APK 与输入操作，不尝试 drive / run-visible / kit
