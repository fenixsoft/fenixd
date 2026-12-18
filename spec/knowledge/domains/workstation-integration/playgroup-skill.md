# Fenix-Playgroup 技能面（探测式可选技能）

<!-- knowledge: capability=playgroup-skill rev=3
     sources=spec/changes/add-playgroup-integration,spec/changes/add-iv-workstation-flavors,spec/knowledge/_inbox/done/iv-agent-phase-time-sinks.md -->

agent 消费 playgroup Windows 工位的技能入口（设计真相源 `docs/plans/2026-12-02-fenixd-playgroup.md` §8）：探测命中走对方仓统一 CLI 接口，未命中静默回退基线车道——技能面永远可用，不把「工位缺席」变成任务失败。

## 规则

- 单文件技能 `skills/fenix-playgroup/SKILL.md`：frontmatter（name/description）可被 skill 目录加载器解析；分发零改动——`install.sh` 既有 skills 软链循环自动覆盖注册 `~/.claude/skills/fenix-playgroup`（指向主树；worktree 实现期内软链悬空属预期，合并主树后解析）。
- 探测是技能执行的第一步，口径与面板一致：读 `~/.fenix-playgroup/registry.json` + `python3 -m playgroup describe --json`，两面同时命中才视为已安装；任一面未命中（文件缺失/不可解析/命令失败/`installed:false`）即回退。
- 命中后经统一 CLI 接口消费工位（在 `/root/fenixd-playgroup` 下执行）：`exec <端点> -- <命令>` 文本通道、`drive <端点> -- <操作>` 结构化通道；只对 `health:healthy` 的端点执行操作，unreachable 端点跳过并在结论中如实标注。
- 按端点 `flavor`（缺字段按 `windows`）给出命令面与边界：`windows` = exec（PowerShell）/ drive / push / kit install / run-visible；`windows-ssh` = exec（PowerShell）与 push，无 drive / run-visible；`linux-ssh` = exec（bash，工作目录 `/workspace`，镜像自带 python3）与 push；`android` = exec（经 adb shell）、`playgroup adb <端点> -- <子命令>`（安装 APK / `input` / `uiautomator` 等）与 push，无 drive / run-visible / kit。对形态不支持的命令 MUST 指明替代路径，MUST NOT 让 agent 盲试；探测与回退语义不变。
- `--dump-dir` 留痕纪律：需要事后核查原始 MCP 请求/响应时显式加 `--dump-dir`（诊断类调用优先带上），按调用落盘原始请求响应与无障碍树原文；操作留痕由对方仓自动写入 JSONL（dashboard 面板时间线数据源），无需手动记录。
- drive 默认 `--text-only`（无截图是缺省纪律）：仅任务明确要求视觉帧时才加 `--allow-visual` 放行（放行会被日志记为 visual_call），MUST NOT 顺手放行；放行只在驱动提供视觉类工具时才有意义（`drive <端点> -- tools/list` 可查当前工具清单，cua-driver 工具清单无 screenshot 类工具时放行无效果）；exec/drive 默认单次 120s，长任务显式 `--timeout`；探测/观察类只读操作优先于变更类操作，变更类操作前先与任务目标对齐。
- 工位会话语义（Windows 工位真机事实）：`exec` 经 Windows OpenSSH 服务执行，远端 shell 在 Session 0；自动登录用户的交互桌面（explorer，VNC 所见）在 Session 1。SSH 会话里 `Start-Process` 起的子进程同样在 Session 0——VNC 桌面上不可见，且 SSH 会话一结束即被杀；要在桌面上可见并在会话结束后仍存活的窗口，走计划任务（`schtasks /Create … /SC ONCE` + `/Run`，缺省交互主体落 Session 1）。
- 等待纪律由会话语义派生：单步必须在 `--timeout` 内同步返回，MUST NOT `-Wait`、后台轮询或无上限死等——被会话结束杀死的窗口进程不会再写完成标记，前台死等只会等满超时；确实更长的步骤显式调大 `--timeout N`，调大后仍超时才判失败并记录原因。
- 已知坑单点承载：`skills/fenix-playgroup/SKILL.md`「已知坑」段是 CLI 消费坑的唯一承载面（`--timeout N` 放在端点名之前、路径用正斜杠、不嵌套 `powershell -Command`、SSH Session 0 语义、等待须同步有上限、`PYTHONUTF8=1`、传输只走 push），动手前先加载 skill，不靠会话记忆重学。
- run-visible 脚本 stderr 纪律（Windows PowerShell 5.1）：run-visible 的包装脚本会把全部输出流合并落盘；脚本内设了 `$ErrorActionPreference = 'Stop'` 时，原生命令写 stderr 会被当成终止错误打断（kit 安装脚本真机实证：pip 一条 WARNING 即中断安装）。kit 的可见安装因此经子进程 `powershell -File` 调用安装脚本；agent 自写脚本不要设 Stop，或把会写 stderr 的原生命令放进子进程。
- 未命中回退：静默回退基线车道（win-vm skill 语义）完成同一任务，不报错终止；win-vm 也不可用时向用户如实说明两车道均不可用并给出建议（安装 fenixd-playgroup 或修复 win-vm），不伪造工位操作结果。
- 零硬依赖：技能不要求安装、不 import fenixd-playgroup 仓代码，仅描述既有契约（registry 路径、CLI 命令、JSONL/dump 纪律）与回退指引；playgroup 完全缺席的环境下技能可加载、可执行回退分支。
- 凭据纪律：一切凭据只进 gitignored `.env`（0600），不出现在日志、转录、提交信息；技能指引内容不含凭据明文或默认密码。
- 软链缺失或需手工注册时，人工回退两步（`ln -sfn` 手工软链 / 重跑 install.sh）连同消费方式、面板语义、远程访问 viewer 的 frp 透传注记一并写入 docs/help 指南页，人类可按文档自助恢复。

## 代码锚点

- 技能面本体：`skills/fenix-playgroup/SKILL.md`（探测步骤、统一接口用法、已知坑承载、留痕与凭据纪律、回退指引单文件承载）
- 软链分发：`install.sh`（skills 软链循环，新技能零改动自动覆盖）
- 消费说明与人工注册回退：`docs/help/guides/21-playgroup-workstation.md`（HELP_DOC_ORDER 已登记）

## 溯源

- 2026-12-04 add-playgroup-integration（spec/changes/add-playgroup-integration/） — 新建本页：探测式可选技能面语义（命中统一接口/未命中回退 win-vm 基线车道）、零硬依赖边界、凭据与留痕纪律、软链分发
- 2026-12-14 add-iv-workstation-flavors（spec/changes/add-iv-workstation-flavors/） — 技能面按端点 flavor 给出四形态命令面与边界（windows / windows-ssh / linux-ssh / android），不支持命令指明替代路径；探测与回退语义不变
- 2026-12-18 iv-agent-phase-time-sinks（spec/knowledge/_inbox/done/iv-agent-phase-time-sinks.md） — 折叠工位会话语义（Session 0/1、Start-Process 存活语义与计划任务替代路径）、派生等待纪律、已知坑单点承载注记、run-visible 脚本 stderr 终止错误纪律、--allow-visual 仅在驱动提供视觉类工具时有意义
