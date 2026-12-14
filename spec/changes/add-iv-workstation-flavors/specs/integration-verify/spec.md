## MODIFIED Requirements

### Requirement: 每轮独占容器编排
每个集成验证轮 MUST 独占一个 playgroup 容器工位（端点命名 `iv-<spec>-<轮次>` 形态），多 SPEC 的集成验证轮 MUST 能并行进行（各自容器互不共享、互不阻塞）；轮次终结（passed/failed/stopped）后系统 MUST 销毁该容器并从 registry 注销端点；车道对容器的全部操作仅经 playgroup CLI（list/create/destroy/exec/drive/describe）完成。每轮 MUST 按工位形态（`windows` / `windows-ssh` / `linux-ssh` / `android`）创建容器：形态来源优先级为「触发请求显式形态 > 配置 `iv.flavor`（缺省 `windows`）」，自动追加轮只取配置；发起 `create` 时 MUST 按形态分配端口并传参——`windows`：SSH / viewer / RDP 三端口（旧版 playgroup 调用序列与既有行为一致），`windows-ssh` / `linux-ssh`：仅 SSH 端口且 MUST NOT 传 `--viewer-port` / `--rdp-port`，`android`：adb 端口（`--adb-port`）与 viewer 端口；`capabilities` 中出现任一新增能力键（键存在即视为新版 CLI，值可为 false）后 `create` MUST 显式传 `--flavor <形态>`，未出现时 `windows` 形态的调用序列 MUST NOT 含 `--flavor`（与变更前逐字节一致）；轮次台账 MUST 记录该轮形态。形态值归一：显式 trigger 参数非法 MUST 400；信号 / 配置中的非法形态值 MUST 回退 `windows` 并留痕（不落 infra 失败）；合法但能力未就绪按下方「探测契约承接与缺席降级」处置。

#### Scenario: 两 SPEC 并行集成验证
- **WHEN** SPEC-A 与 SPEC-B 的集成验证轮同时活跃
- **THEN** 两个容器同时存在，各自场景进度与日志互不串扰，任一轮失败不影响另一轮

#### Scenario: 轮结束容器销毁
- **WHEN** 集成验证轮进入终态（passed/failed/stopped）
- **THEN** 车道对该轮容器执行销毁并确认 registry 端点移除，泄漏容器在后续巡检中被标记清理

#### Scenario: 崩溃后孤儿容器收敛
- **WHEN** daemon 在轮活跃期重启，registry 中存在 `iv-` 前缀孤儿端点
- **THEN** 车道将孤儿端点标记为废弃并销毁，不将其误分配给新轮

#### Scenario: 按形态建轮
- **WHEN** 以 `linux-ssh` 形态发起轮且 playgroup 已上报 `linux_ssh` 能力
- **THEN** `create` 调用含 `--flavor linux-ssh --ssh-port <N>`、不含 viewer / rdp 端口参数，台账 `flavor` 为 `linux-ssh`

#### Scenario: 缺省形态零变化
- **WHEN** 未配置 `iv.flavor`、请求未带形态且 playgroup 未上报新能力键
- **THEN** `create` 调用序列与变更前逐字节一致（三端口、无 `--flavor`）

### Requirement: agent 车道场景执行与留痕
集成验证轮 MUST 由 LLM agent 车道执行：agent 会话持有轮次工位与集成场景清单，逐项实际操作 Windows（CLI 命令与桌面 drive 操作）完成验证；每场景 MUST 产出 pass/fail 判词、操作留痕（playgroup JSONL 事件）与必要截图（`--allow-visual` 时落 `.history`），进度实时写回轮次记录供 GUI 观察。场景清单 MUST 来自 SPEC 声明（tasks/design 内声明的集成场景），未声明清单的集成验证轮按 SPEC 交付物冒烟清单执行并在报告中注明来源。工位指引 MUST 按轮次形态给出命令面与边界：`windows` 沿用既有指引（PowerShell exec / 桌面 drive / push / kit / run-visible）；`windows-ssh` = PowerShell exec 与 push，无 drive / run-visible（桌面类场景不可执行须如实判词）；`linux-ssh` = bash exec、工作目录 `/workspace`、镜像自带 python3（`kit install` 走快速路径）、push，无 drive / run-visible；`android` = `exec` 经 adb shell、`playgroup adb <端点> -- <子命令>` 承担安装 APK / `input` / `uiautomator` 等操作、push，无 drive / run-visible / kit。

#### Scenario: 场景逐项留痕
- **WHEN** agent 执行场景 2「桌面无障碍树读取」并判 pass
- **THEN** 轮次记录中场景 2 状态为 pass，JSONL 含对应 exec/drive 事件，时间轴节点进度同步为 2/N

#### Scenario: 场景失败即轮次失败候选
- **WHEN** agent 在场景 3 反复重试后仍无法完成
- **THEN** 场景 3 判 fail 并记录失败原因（如定位超时），轮次继续或按车道策略终止，判词与证据保留

#### Scenario: Linux 轮工位指引
- **WHEN** 轮次形态为 `linux-ssh`
- **THEN** 下发给 agent 的工位指引含 bash 命令面、`/workspace` 工作目录与「无 drive / run-visible」边界，不含桌面操作段落

#### Scenario: Android 轮工位指引
- **WHEN** 轮次形态为 `android`
- **THEN** 工位指引含 `exec` 经 adb shell、`playgroup adb` 子命令透传与不支持命令的替代路径

### Requirement: 探测契约承接与缺席降级
集成验证车道 MUST 承接既有双面探测语义：`~/.fenix-playgroup/registry.json` 存在可解析且 `playgroup describe --json` 返回 `installed:true` 方视为工位可用；探测失败按未安装语义处理（有限超时、不重试风暴、不产生告警）。playgroup 缺席时，集成验证轮 MUST 标记为 infra 失败落账（注明"工位未安装"），MUST NOT 崩溃、MUST NOT 阻塞与集成验证无关的车道，fenix 核心对其余功能零影响。形态可用性 MUST 以 `describe --json` 的 `capabilities` 判定：`windows` 恒可用，`windows_ssh` / `linux_ssh` / `android` 为真的形态可用，未上报新能力键的旧版 playgroup 等价于仅 `windows` 可用；探测结果 MUST 携带 `capabilities`（`describe --json` 原样，缺失为 `None`）供车道建轮与 trigger 受理共用同一次探测。请求了不可用形态时——自动追加轮 MUST 以 infra 失败落账（原因=工位形态未就绪，不建容器、不重试），手动触发 MUST 受理为 200 + `{ok:false, flavor_unavailable:true}`。

#### Scenario: 工位缺席时轮次 infra 失败
- **WHEN** 在未安装 playgroup 的机器上触发集成验证轮
- **THEN** 轮次立即以 infra 失败落账（原因=工位未安装），不创建容器，核心与其余 SPEC 调度不受影响

#### Scenario: describe 超时按未安装处理
- **WHEN** `playgroup describe --json` 超过探测超时窗口未返回
- **THEN** 与 registry 缺失同语义处理，轮次 infra 失败，无重试风暴

#### Scenario: 形态未就绪的自动轮
- **WHEN** 配置 `iv.flavor: linux-ssh` 而 `capabilities.linux_ssh` 不为真时 SPEC 进入集成验证
- **THEN** 轮次以 infra 失败落账（原因=工位形态未就绪），不创建容器

#### Scenario: 旧版 playgroup 仅缺省形态
- **WHEN** `describe` 输出无任何新能力键
- **THEN** 仅 `windows` 形态可用，`windows` 轮次照常建立

#### Scenario: 非法配置或信号形态回退缺省
- **WHEN** 配置 `iv.flavor: macos`（或触发信号携带非法形态）且 SPEC 进入集成验证
- **THEN** 轮次按 `windows` 建轮并留痕，不因非法值落 infra 失败
