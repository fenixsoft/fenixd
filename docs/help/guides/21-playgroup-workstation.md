# 测试工位

> 最后更新：2026-12-19 ｜ 适用版本：≥ v0.2.31

本页介绍 playgroup 提供的测试工位形态、各形态的命令面与实况观看方式、集成验证轮如何选择和消费工位，以及安装注册与远程访问实况的方法。

playgroup 是**可选独立安装**的测试工位项目，独立仓库为 fenixd-playgroup。它把容器化工位与物理机端点统一到同一 CLI 操作面 `python3 -m playgroup ...`，供 agent 执行远程命令，其中 Windows 桌面工位还可以驱动桌面状态。Fenix 框架对它是**只读消费、零硬依赖**；没装 playgroup 的机器上，框架核心功能完全不受影响，Dashboard 不显示工位观察入口，agent 技能自动回退基线车道。

```mermaid
flowchart LR
    A[agent / Dashboard] --> B{探测双面}
    B -- registry 缺失<br/>或 describe 失败 --> F[未安装语义]
    F --> G[观察入口隐藏<br/>agent 回退 win-vm 基线车道]
    B -- 两面同时命中 --> C[统一 CLI 消费<br/>exec / drive / adb / describe]
    C --> H[JSONL 操作留痕<br/>Dashboard 时间线可见]
```

## 工位形态

playgroup 以形态（flavor）区分工位。每个端点在 `describe --json` 里用 `flavor` 字段标明形态，缺字段时按 `windows` 处理。各形态的差异见下表。

| 形态 | 系统 | 命令通道 | 实况画面 | 适用场景 |
|---|---|---|---|---|
| `windows`（缺省） | Windows 11 桌面 | SSH，默认 shell 为 PowerShell；另有桌面结构化通道 | 桌面实况 | 桌面程序，以及需要看界面或点按钮的验证 |
| `windows-ssh` | 与 `windows` 共用同一系统盘 | SSH，PowerShell | 终端实况 | Windows 上的纯命令验证，例如命令行工具与服务端程序 |
| `linux-ssh` | Debian，slim 基座 | SSH，bash | 终端实况 | Linux 目标程序、脚本与构建类验证 |
| `android` | Android 14 容器 | adb | Android 画面 | APK 安装、输入注入与控件树抓取等自动化 |

`windows-ssh` 与 `windows` 使用同一份系统盘镜像，差别只在是否映射画面与远程桌面端口，因此两者的被测环境完全一致。`linux-ssh` 与 `android` 的镜像由 playgroup 侧烘焙，基座选用 slim 变体以控制体积。Android 工位的 adb 端口只绑定在本机回环地址，不会暴露到局域网。

## 工位探测

框架用**双面探测**判定 playgroup 是否可用，两面同时命中才视为已安装。manifest 面检查 `~/.fenix-playgroup/registry.json` 是否存在且可解析；活性面在 fenixd-playgroup 仓目录下执行 `python3 -m playgroup describe --json`，看它能否在 5 秒窗口内返回 `"installed": true`。

任一面未命中，无论是文件缺失或损坏、子进程超时，还是返回 `installed: false`，一律按「未安装」处理。此时 Dashboard 不显示工位观察入口，不报错也不留空壳，agent 技能回退基线车道。探测结果缓存 60 秒，不会每次刷新都拉起子进程。

describe 的输出同时说明哪些形态可用。`windows` 形态不需要能力键，恒可用；其余能力以下表为准。

| `capabilities` 键 | 为真时的含义 |
|---|---|
| `windows_ssh` | 可建 `windows-ssh` 工位 |
| `linux_ssh` | 可建 `linux-ssh` 工位 |
| `android` | 可建 `android` 工位 |
| `terminal` | 支持终端实况 |

## Agent 消费工位

安装框架后，agent 侧会有 `fenix-playgroup` 技能，位于 `skills/fenix-playgroup/`，随 install.sh 软链分发。它是**探测式可选技能**：命中工位则经统一 CLI 操作，未命中则静默回退 win-vm 基线车道继续任务，不报错终止。技能按端点的 `flavor` 选择命令面，下表给出各形态可用的命令与示例，命令均在 fenixd-playgroup 仓目录下执行。

| 命令 | 用途 | 可用形态 | 示例 |
|---|---|---|---|
| `describe --json` | 探测，输出 manifest、端点健康与能力键 | 全部 | `python3 -m playgroup describe --json` |
| `exec <端点> -- <命令>`（Windows） | SSH 文本通道，PowerShell，无截图 | `windows`、`windows-ssh` | `python3 -m playgroup exec win11 -- hostname` |
| `exec <端点> -- <命令>`（Linux） | SSH 文本通道，bash，工作目录 `/workspace`，自带 python3 | `linux-ssh` | `python3 -m playgroup exec lv-1 -- uname -s` |
| `exec <端点> -- <命令>`（Android） | 经 adb shell 执行，退出码原样透传 | `android` | `python3 -m playgroup exec an-1 -- getprop ro.build.version.release` |
| `adb <端点> -- <adb 子命令>` | 原样透传 adb 子命令，例如安装 APK、注入输入、导出控件树 | `android` | `python3 -m playgroup adb an-1 -- install -r /tmp/app.apk` |
| `drive <端点> -- <工具> [k=v ...]` | MCP over SSH 结构化通道，读取桌面状态、点击等 | `windows` | `python3 -m playgroup drive win11 -- get_desktop_state` |
| `push <端点> --local <宿主文件> --remote <路径>` | 文件投递，落位前校验 sha256；Windows 与 Linux 走 scp，Android 走 adb push | 全部 | `python3 -m playgroup push win11 --local ./repo.tar --remote C:/iv/repo.tar` |
| `kit install <端点> [--visible]` | 工位 Python 运行时幂等离线安装；`--visible` 让安装过程进桌面可见窗口；`linux-ssh` 自带 python3，走快速路径 | `windows`、`linux-ssh` | `python3 -m playgroup kit install win11 --visible` |
| `run-visible <端点> --script <宿主 .ps1> [--keep]` | 在工位桌面的可见窗口执行脚本，同步返回输出与退出码；`--keep` 让窗口留到工位销毁 | `windows` | `python3 -m playgroup run-visible win11 --script ./step.ps1 --keep` |

对形态不支持的命令，CLI 以退出码 2 拒绝并说明原因，例如对 SSH 工位调用 `drive`。agent 应改走表中的可用命令，并在判词里如实注明哪些场景无法执行。

`push` / `kit` / `run-visible` 需要较新版本的 fenixd-playgroup。旧版本上这些命令不存在时，agent 的脚本改经 `exec` 同步执行，把输出重定向到工位文件后读回，并在判词 note 中留痕。`run-visible` 存在的原因在于 `exec` 经 Windows OpenSSH 服务执行，其中起的进程在 Session 0，Dashboard 内嵌的桌面属于交互会话，看不到这些进程，且 SSH 会话结束即被杀。

以下纪律约定由 skill 与 agent 共同遵守。

- **drive 默认无截图**，`--text-only` 语义已内建为缺省：产出无障碍树文本，不采视觉帧；确需视觉输出才显式加 `--allow-visual`，该调用会被日志记录。
- **`--dump-dir` 留痕**：诊断类调用显式加 `--dump-dir <目录>`，按调用落盘原始 MCP 请求与响应，以及无障碍树原文，便于事后核查。
- 只读优先，describe、get_desktop_state 与只读文本命令等观察类操作优先于变更类操作。
- 每次操作自动留痕于 `~/.fenix-playgroup/logs/<端点>.jsonl`，Dashboard 的操作日志区读它，用户在 GUI 中能看到 agent 对工位做了什么。

## 选择工位形态

集成验证轮按形态建容器。轮次形态的来源优先级为：触发请求显式携带的 `flavor` 高于配置 `iv.flavor`，后者高于 `windows`。手动触发时，详情页「发起集成验证」的确认层与轮次弹窗的「重新发起」都提供「工位形态」选择，选项只列出当前可用的形态；可用形态只有 `windows` 时不显示选择器。

配置键写在项目级 `.fenix/config.yaml`，自动追加轮只取这个配置值。

```yaml
iv:
  flavor: linux-ssh   # windows（缺省）/ windows-ssh / linux-ssh / android
```

形态未就绪时的结果因触发方式而异。配置了未就绪形态的自动轮以 infra 失败落账，原因为工位形态未就绪，不建容器也不重试；手动触发时前端提示「该工位形态未就绪」且不发起轮次。系统不会根据 SPEC 内容推断该测哪个平台，需要 Linux 或 Android 工位的 SPEC 请在触发时选择，或为项目配置缺省形态。

各形态的轮次容器在端口、启动时长与系统盘来源上的差异见下表。

| 形态 | 分配的宿主端口 | 启动到就绪 | 系统盘来源 |
|---|---|---|---|
| `windows` | SSH、画面、远程桌面 | 约 20 秒 | 只读金盘加每轮临时写层 |
| `windows-ssh` | SSH | 约 20 秒 | 与 `windows` 同一金盘 |
| `linux-ssh` | SSH | 数秒 | 镜像自带 |
| `android` | adb、画面 | 约 40 到 90 秒 | 镜像自带，数据随容器销毁 |

## 在 Dashboard 观察工位

工位观察的入口在 SPEC 详情页。运行时间轴的集成验证节点展示轮次号、状态与工位形态；点开节点进入轮次弹窗，弹窗包含实况页签、场景清单与操作日志区。实况页签按形态显示不同画面，这些画面都是纯观察，观察者的键盘与鼠标不会进入被测工位。

| 形态 | 实况页签 | 内容 |
|---|---|---|
| `windows` | 桌面实况 | 工位桌面，经同源反代嵌入 noVNC |
| `android` | Android 画面 | 设备屏幕，经同源反代嵌入 noVNC |
| `windows-ssh`、`linux-ssh` | 终端实况 | agent 经 `exec` 执行的命令与输出，以终端样式实时回放，错误输出显示为红色 |

各形态的实况画面如下，依次是 Windows 桌面工位与 Android 工位的 VNC 画面，以及 `windows-ssh` 与 `linux-ssh` 工位的只读终端。终端里的命令头带时间戳，命令失败时错误输出以红色显示。

![windows 桌面形态的桌面实况：Windows 11 桌面上一个由 run-visible 启动的 PowerShell 窗口，打印主机名、系统版本、用户与 shell 版本，窗口随工位保留](../images/21-live-windows-desktop.png)

![android 形态的 Android 画面：设备屏幕上打开的英文 Settings 应用，列出网络、已连接设备、应用与通知等条目](../images/21-live-android.png)

![windows-ssh 形态的终端实况：带时间戳的 PowerShell 命令与输出，含系统版本表、进程表与 C 盘用量表，最后一条命令的错误输出以红色显示](../images/21-live-terminal-windows-ssh.png)

![linux-ssh 形态的终端实况：带时间戳的 bash 命令与输出，含发行版信息、内核版本、Python 与 git 版本、工作目录列表，最后一条命令的错误输出以红色显示](../images/21-live-terminal-linux-ssh.png)

终端实况由 playgroup 侧的只读终端服务提供。工位没有画面可看时，观察者看到的是 agent 实际执行的命令流，这与桌面工位看屏幕是不同的观察方式。弹窗另有「弹出实况窗口」按钮，可在独立窗口观看。详见 [Dashboard 操作手册](08-dashboard.md)。

支撑这些视图的只读接口包括 viewer 同源反代 `/api/playgroup/viewer/<端点>/`，它只转发 registry 登记地址；`/api/playgroup/summary` 的端点白名单含 `flavor`、`viewer_kind` 与 `terminal_available`；`/api/playgroup/logs/<端点>` 提供日志尾读。

未安装 playgroup 的机器上，集成验证入口只给出未安装提示，不发起轮次，也不会产生 5xx。工位侧任何故障都不会影响页面其余区块。

## 集成验证的容器消费语义

集成验证轮是 Fenix Harness 对工位的**生命周期型消费**，与上文 agent 会话的一次性 exec 消费不同。每个集成验证轮独占自己的容器工位，期望端点名形如 `iv-<spec>-<轮次>`；CLI 暂不支持自定义 id 时，以轮次台账的「轮↔实际端点」映射为准。多 SPEC 的集成验证轮并行进行，容器互不共享。

轮次工位用后即毁。Windows 形态从只读金盘启动，每轮只写自己的临时写层，系统盘本身保持只读；Linux 与 Android 形态直接从镜像启动。首次使用某个形态前，playgroup 侧需要先完成金盘或镜像的制作。轮次进入终态后，无论通过、失败还是已终止，系统都会对该轮容器执行 `playgroup destroy` 并确认 registry 端点移除。daemon 崩溃重启后的巡检会把 registry 中 `iv-` 前缀且无活跃轮对应的孤儿端点标记销毁。

同时执行的轮数受 `iv.max_parallel` 配置上限约束，缺省 2；超出的轮次排队等待，以防多容器内存叠加失控。playgroup 未安装的机器上发起轮次会立即以 infra 失败落账，原因为工位未安装，不创建容器，也不重试或告警；fenix 核心与其余车道零感知，测试套件在无 playgroup 机器上全绿。

## 安装与注册

fenixd-playgroup 是独立项目，安装步骤见其自身文档。各形态还有各自的一次性准备，Linux 工位与 Android 工位需要先烘焙镜像，Android 工位还要求宿主加载 binder 内核模块，具体命令见 fenixd-playgroup 仓库的 docs/help/manual-steps.md。完成安装后，回到本框架一侧只需注册 agent 技能软链，方式如下。

```bash
# 方式一（推荐）：重跑框架 install.sh，skills/ 下全部技能统一软链
./install.sh

# 方式二：人工注册单条软链
ln -sfn /root/fenix-harness/skills/fenix-playgroup ~/.claude/skills/fenix-playgroup
readlink ~/.claude/skills/fenix-playgroup   # 校验指向正确
```

注册后新开的 agent 会话即可加载 fenix-playgroup 技能。若软链已存在但指向异常，用上面的 `ln -sfn` 原子重指即可，该操作幂等。

Dashboard 侧的工位观察入口需要重启 dashboard 进程才生效，新路由与前端产物随重启加载。

## 远程访问实况

画面端口与只读终端服务端口都绑定在 `127.0.0.1`，本机浏览器直连可达。远程用户经 frp 隧道访问 8787 端口的 Dashboard 时，实况走**同源反向代理**，不需要为这些端口单独开隧道。仅当反向代理的 WebSocket 透传在特定部署形态下受阻，表现为实况黑屏、浏览器控制台报 WebSocket 连接失败时，回退方案是为画面端口加 frp 透传，例如把 8007 透传到本机 8007；此时实况直连画面端口，其余面板功能不受影响。

## 凭据与安全纪律

- 工位凭据，例如 SSH 密码，只存在于 fenixd-playgroup 仓的 gitignored `.env` 文件中，权限为 0600，由其 CLI 自行读取；框架侧不存储、不透传任何凭据。Android 工位没有登录凭据，adb 端口只绑定本机回环地址。
- Dashboard 的工位 API 是**只读白名单载荷**，端点的 SSH 地址、adb 地址、用户名与凭据引用不会出现在任何 API 响应中。
- 终端实况的转录文件只存命令与输出，写入前对凭据做脱敏；观察页面恒为只读。
- 数据落盘敏感面的一般纪律见[安全与隐私](17-safety-privacy.md)。

## 相关文档

- [Dashboard 操作手册](08-dashboard.md) — 工位观察入口与轮次弹窗
- [CLI 操作手册](../reference/04-cli.md) — 框架自身 /fenix-* 技能详解
- [API 参考](../reference/18-api-reference.md) — 集成验证端点与 `flavor` 参数
- [安全与隐私](17-safety-privacy.md) — 凭据与数据落盘的框架级纪律
- [帮助中心首页](../README.md) — 返回本帮助中心
