---
name: fenix-playgroup
description: Use when the agent needs to operate a test workstation (Windows desktop, Windows SSH, Linux SSH, or Android; run commands, drive UI/desktop state, check workstation health) and a fenixd-playgroup deployment may exist on this machine. Probing skill that consumes the workstation via the unified playgroup CLI when installed, and silently falls back to the win-vm baseline lane when not.
---

# Fenix: 测试工位消费（playgroup，探测式可选技能）

本技能是**探测式可选面**：fenixd-playgroup（独立仓）安装在本机时，经其统一
CLI 消费测试工位（`windows` 桌面 / `windows-ssh` 纯命令 / `linux-ssh` 纯命令 /
`android` redroid）；未安装时**回退基线车道（win-vm skill 语义）正常继续，
不报错终止**。本技能不要求、不 import fenixd-playgroup 仓的任何代码。

## 第一步：探测（双面，缺一即未安装）

1. 读 manifest：`~/.fenix-playgroup/registry.json`（0600）。文件缺失或不可解析
   → registry 面未命中。
2. 跑活性校验：`cd /root/fenixd-playgroup && python3 -m playgroup describe --json`
   （子进程自然超时按失败计）。命令失败、输出非 JSON、或返回
   `"installed": false` → describe 面未命中。

**两面同时命中才视为已安装**。任一面未命中 → 走「回退基线车道」。

命中后从 describe JSON 读取端点清单：每个端点含 `id` / `kind`
（container/physical）/ `health`（healthy/unreachable）/ `flavor`
（`windows` / `windows-ssh` / `linux-ssh` / `android`；缺字段按 `windows`）/
`viewer`（http://127.0.0.1:8006 系或 null）。**只对 `health: "healthy"` 的端点
执行操作**；unreachable 端点跳过并在结论中如实标注（容器已停止属正常状态，
不是错误）。**动手前先按 `flavor` 选命令面（见下节），不要对不支持的命令盲试。**

## 第二步：经统一 CLI 接口消费工位（仅已安装）

一切操作在 `/root/fenixd-playgroup` 目录下执行：

```bash
# 文本通道（SSH/PowerShell，无截图）：exec <端点> -- <命令>
python3 -m playgroup exec win11 -- hostname
python3 -m playgroup exec win11 -- "Get-Process | Select-Object -First 5"   # 远端宿主已是 PowerShell，直接写语句
python3 -m playgroup exec --timeout 600 win11 -- tar -xf C:/iv/repo.tar      # --timeout 放在端点名之前

# 结构化通道（MCP over SSH，默认 --text-only 无障碍树，无截图）：
python3 -m playgroup drive win11 -- get_desktop_state
python3 -m playgroup drive win11 -- list_windows
python3 -m playgroup drive win11 -- tools/list        # 驱动实际工具清单（2026-12-11 实测无 screenshot 类工具）
python3 -m playgroup drive win11 -- click x=100 y=200

# 文件投递（SFTP + sha256 校验）：push <端点> --local <宿主文件> --remote C:/<路径>
python3 -m playgroup push win11 --local ./repo.tar --remote C:/iv/repo.tar

# 工位 Python 运行时（幂等离线安装：Python embeddable + pytest 等）：kit install <端点>
python3 -m playgroup kit install win11                # 之后用 C:/playgroup/py/python.exe
python3 -m playgroup kit install win11 --visible      # 安装过程进桌面可见窗口（窗口保留）

# 桌面可见执行（交互会话里弹窗运行脚本，同步返回输出与退出码）：
python3 -m playgroup run-visible win11 --script ./step.ps1
python3 -m playgroup run-visible win11 --script ./step.ps1 --keep   # 窗口留到工位销毁（一次性工位）
```

- **`--dump-dir` 留痕纪律**：需要事后核查原始 MCP 请求/响应时显式加
  `--dump-dir <目录>`（或环境变量 `PLAYGROUP_DUMP_DIR`）——按调用落盘原始
  请求响应与无障碍树原文。诊断类调用优先带上；常规操作可不带。
- **drive 默认 `--text-only`**：无截图是缺省纪律；仅任务明确要求视觉帧且驱动
  提供视觉类工具时才加 `--allow-visual` 放行（放行会被日志记为 visual_call）。
  MUST NOT 顺手放行。
- **超时**：exec/drive 默认单次 120s；长任务显式 `--timeout`。
- **只读优先**：探测、观察类操作（describe / get_desktop_state / 只读文本命令）
  优先于变更类操作；变更类操作前先与任务目标对齐。
- **旧版 playgroup 兼容**：`push` / `kit` / `run-visible` 不存在时（命令报
  unrecognized），脚本改经 exec 同步执行（输出重定向到工位文件后读回）；投递与
  运行时退回最小替代路径（宿主临时 HTTP 服务 + 工位 `Invoke-WebRequest` 拉取），
  并在判词 note 中留痕所用替代路径。
- 操作留痕自动写入 `~/.fenix-playgroup/logs/<endpoint>.jsonl`（dashboard
  playgroup 面板的时间线数据源），无需手动记录。

## 按端点形态选择命令面（flavor，缺字段按 windows）

| flavor | 命令面 | 不可用命令与替代路径 |
| --- | --- | --- |
| `windows`（Windows 桌面） | `exec`（PowerShell）/ `drive`（无障碍树或视觉）/ `push` / `kit install` / `run-visible` | 无 |
| `windows-ssh`（Windows 纯命令） | `exec`（PowerShell）/ `push` | 无桌面：`drive` / `run-visible` / `kit --visible` 不可用。桌面类场景（无障碍树/截图/可见窗口）MUST NOT 盲试——按实际不可执行如实 fail/skip 并记录原因；桌面操作改用 `exec` 的 PowerShell 命令（如 `Get-Process`、`Get-ChildItem`）完成可命令化部分 |
| `linux-ssh`（Linux 纯命令） | `exec`（bash，工作目录 `/workspace`，镜像自带 python3）/ `push` / `kit install`（快速路径） | 无桌面：`drive` / `run-visible` 不可用；桌面类场景按不可执行如实判词。文件路径用 `/workspace/...` |
| `android`（redroid） | `exec`（经 adb shell）/ `playgroup adb <端点> -- <子命令>` / `push` | 无 `drive` / `run-visible` / `kit`：安装 APK 用 `adb … -- install <apk>`、输入用 `adb … -- input tap/swipe/text`、读 UI 树用 `adb … -- uiautomator dump`；桌面类操作一律经 adb 子命令完成 |

```bash
# 纯命令工位（windows-ssh / linux-ssh）：exec + push，无 drive
python3 -m playgroup exec linux-box -- pwd                     # /workspace
python3 -m playgroup exec --timeout 600 linux-box -- python3 -m pytest -q
python3 -m playgroup push linux-box --local ./repo.tar --remote /workspace/repo.tar

# Android：exec 经 adb shell；安装/输入/UI 树经 adb 子命令透传
python3 -m playgroup exec android-1 -- getprop ro.build.version.release
python3 -m playgroup adb android-1 -- install /data/local/tmp/app.apk
python3 -m playgroup adb android-1 -- input tap 540 1200
python3 -m playgroup adb android-1 -- uiautomator dump /sdcard/ui.xml
python3 -m playgroup push android-1 --local ./app.apk --remote /data/local/tmp/app.apk
```

## 已知坑与标准姿势（真机实测，2026-12-11 / 12-14）

- **`--timeout` 必须放在端点名之前**：exec/drive 的 argparse 用 REMAINDER，
  端点名之后的参数整体透传给 ssh（`unknown option: --timeout`）。
- **路径用正斜杠**（`C:/iv/repo.tar`）：反斜杠会被 exec 转义层吞掉。
- **不要再嵌套 `powershell -Command "..."`**：exec 的远端宿主已是 PowerShell，
  嵌套会剥掉内层引号。复杂 payload 用 `-EncodedCommand`（UTF-16LE base64），
  或把脚本 `push` 成文件后 `-File` 执行。
- **SSH 里起的进程在 Session 0，桌面/VNC 上看不到**；SSH 会话结束还会连带杀掉
  其中起的子进程。需要观察者可见的窗口只用 `run-visible`（经计划任务落到交互
  会话）。
- **观察者只看得到 run-visible 的窗口**：探测、push、exec 都是后台操作，VNC 上
  不显示。一次性工位上，工位侧的实质步骤（解压、安装、冒烟、测试）都写成脚本经
  `run-visible … --keep` 执行，窗口留到工位销毁。
- **等待要同步、有上限**：单步在 `--timeout` 内返回；MUST NOT `-Wait`、后台
  轮询或无上限等待。
- **中文/UTF-8 输出**：先 `$env:PYTHONUTF8='1'`（否则中文 stdout 走 cp1252 报错）。
- **run-visible 脚本里不要设 `$ErrorActionPreference = 'Stop'`**：包装脚本会把
  全部输出流合并落盘，PS 5.1 下原生命令写 stderr 会被当成终止错误（kit 安装脚本
  真机踩过：pip 的一条 WARNING 把安装打断）。确需 Stop 时，把会写 stderr 的原生
  命令放进子进程：`powershell -NoProfile -ExecutionPolicy Bypass -File <脚本>`。
- **传输保真**：用 `push`（自带 sha256 校验）；push 可用时 MUST NOT 自建 HTTP
  服务投递或经 exec 内联传文件内容。

## 未安装：回退基线车道（不报错终止）

任一探测面未命中时，**静默回退**到本机可用的基线车道完成同一任务：

- 优先按 **win-vm skill** 语义操作本地 Windows 11 虚拟机（SSH 文本通道）。
- win-vm 也不可用时，向用户如实说明两车道均不可用，并给出建议（安装
  fenixd-playgroup 或修复 win-vm），不要伪造工位操作结果。

MUST NOT 在未安装机器上反复重试探测或尝试安装 fenixd-playgroup（安装属
部署动作，见 `docs/help/guides/21-playgroup-workstation.md`）。

## 凭据纪律（强制）

- 工位凭据（SSH 密码等）只存在于 fenixd-playgroup 仓的 gitignored `.env`
  （权限 0600），由其 CLI 自行读取；本技能的一切指引与调用**不携带、不回显
  凭据**。
- 凭据 MUST NOT 出现在命令行参数、日志、转录、提交信息或 dump 产物摘要中；
  `--dump-dir` 产物属本地诊断留痕，不在结论/回复中整段转录。
- 需要用户提供凭据时，指引其写入 `.env`(0600)，而不是粘贴进对话。
