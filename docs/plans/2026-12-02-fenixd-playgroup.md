# fenixd-playgroup 设计（2026-12-02 brainstorm 定稿）

> 状态：设计已经用户批准（本日 brainstorm 会话）。立项位置：`/root/fenixd-playgroup`（独立项目，经 fenix-new 立项，不在 fenixd 仓库内立项）。本文档为设计真相源记录。

## 1. 背景与痛点

fenix 框架在 Windows 桌面程序、Android 应用等场景的测试与问题重现长期困难。既有通道的实战记录：

- **2026-11-12 G1 过机**（fenixd 会话 session-f7b13e7f）：fenix 经 QEMU monitor 通道（sendkey/type/mouse + 每步截图 ppm→模型）几十轮完成 25 条清单，凭据靠 sshpass 暴力试错。
- **2026-11-28 dockur 容器内复现客户端更新失败**（fenixd 会话 session-d8bd2d88，11-28 17:24 起）：同类截图循环驱动 Guest 安装 dsh web、配下载源、复现更新失败。
- 用户裁决的痛点（原话）：「fenix通过RDP截图、分析来操作windows，最终也解决问题，但是消耗大量的token去解析图形，效率也非常低下」。

结论：通道能用，**成本结构不行**——视觉解析应下沉到工位内完成，对 fenix 只暴露文本与结构化结果。

## 2. 目标

建一套容器驱动的桌面测试工位（v1 = Windows 全链），独立项目 **fenixd-playgroup**：

1. 容器工位：dockur/windows 基座，预装系统与支持组件，固定凭据可编程取用（杜绝猜密码）。
2. 双接口：CLI 文本通道（OpenSSH Server + PowerShell）+ GUI 结构化通道（cua-driver，无障碍树优先，截图按需）。
3. 实况观看：fenix dashboard 内嵌工位画面（dockur 8006 viewer）与操作日志。
4. 双消费形态：verify runner 无人值守脚本化 + fenix agent 交互式（同一套无状态命令集）。
5. 预装镜像封装为 docker 镜像，可在其他服务器快速部署（用户新增需求）。
6. 物理机引导器：openssh/cua-driver 等无 OS 组件独立封装，用户提供登录凭据即可全自动部署到真实物理 Windows 机并纳管（用户新增需求）。

### 非目标（v1）

- Android / macOS / Linux 工位（后续阶段）。
- 多工位并行调度。
- GPU 加速。

## 3. 调查结论（2026-12-02 核实）

- **trycua/cua 对 Windows = Supported**：Win32 + UI Automation 无障碍树 + 原生输入 + 窗口消息，覆盖 Electron/Tauri/WPF/WinUI 3/WebView2；MIT 许可。安装 `irm https://cua.ai/driver/install.ps1 | iex`。
- **`--text-only` 模式**：完全不发截图，基于无障碍树 element_token/snapshot_id 工作——对 token 痛点是结构性解法；截图仅在需要时按需取。
- **Windows-over-SSH 官方姿势**：Windows OpenSSH 跑在 Session 0（无桌面），须在交互会话内 `cua-driver autostart enable` + `autostart kick` 起常驻守护；SSH 侧以 `cua-driver mcp --socket \\.\pipe\cua-driver` 经命名管道代理（MCP over SSH stdio）；SSH 与桌面会话必须同一 Windows 账户（SID 一致）。此姿势对 dockur Guest 与物理机通用。
- 边界：cua 不能向提权（elevated）窗口注入输入（场景设计避开 UAC 窗口）；cua-perception 视觉扩展为 AGPL（不引入）；旧包 cua-computer/cua-agent 已废弃。
- **dockur/windows 机制**：base image `dockurr/windows`（MIT），需 /dev/kvm + /dev/net/tun + NET_ADMIN；8006=web viewer；`/storage` 卷持久化磁盘（重启直引导已装系统）；`/oem` 目录→C:\OEM 且 install.bat 在安装末段自动执行；`USERNAME`/`PASSWORD` env 安装期注入固定凭据；README 无官方预装镜像分发章节 → 派生镜像走 `FROM dockurr/windows` + 内置已装磁盘路线（需 spike）。
- 备选基座：`ghcr.io/trycua/windows:2022`（自托管 windows 容器镜像，amd64，内置 cua 相关组件）——Windows Server 底座备选。

## 4. 总体架构

**统一端点抽象**：容器工位与物理机对 fenix 呈现同一形状。

```
Endpoint = {
  id,                       # 稳定标识
  kind: container | physical,
  ssh: { host, port, user, auth },        # CLI 通道
  driver: "MCP over SSH",                 # cua-driver --socket \\.\pipe\cua-driver
  viewer: "http://<host>:8006",           # 容器工位；物理机无
  creds_file: ".env (0600)"               # 凭据永不入库，缺项 fail-loud
}
```

操作流：fenix → `playgroup` CLI → SSH → Windows Guest/物理机 →（PowerShell 直执行 | cua-driver 命名管道代理 MCP）→ 文本/结构化结果返回。

## 5. 容器工位设计

- docker compose 起 `dockurr/windows`：Win11、KVM、8G RAM / 4C。
- 首次 provisioning：`/oem` bootstrap 脚本预装——OpenSSH Server（默认 shell = PowerShell）+ cua-driver（install.ps1 + autostart enable）+ 自动登录 + 固定凭据。
- 装毕快照 `/storage` 磁盘 → 派生镜像：`FROM dockurr/windows` + COPY 内置磁盘入 `/storage`，使 `docker run` 即刻可用（跳过下载安装阶段），支持在其他服务器快速部署。
- 再生流程：`make provision`（从零装机）→ `make bake`（烘焙派生镜像）。镜像 tag = 内容摘要。

## 6. 物理机引导器（enroll）

- `playgroup enroll --host <ip> --user <u> --pass <p>` 一条命令全自动：破冰 → 部署 → 纳管，产出标准 endpoint。
- 破冰通道 = RDP 本身（2026-12-02 实测：物理机防火墙仅开 3389，WinRM/SSH 未开；`xfreerdp /auth-only` 可作为凭据有效性判据）：
  - RDP 登录信息 alternate shell 字段让登录即执行 bootstrap.ps1；
  - xfreerdp drive redirection（`/drive:`）把 bootstrap 载荷送入靶机；
  - bootstrap 部署 OpenSSH Server + cua-driver + autostart → 通道切换到 SSH；
  - 备选：组策略拦截 alternate shell 时降级 WinRM（若可用）或一次性人工辅助。
- 靶机已知信息：192.168.20.119:3389，宿主侧经 socat `rdp-forward-7789.service`（`0.0.0.0:7789 → 192.168.20.119:3389`）转发；凭据 `icyfenix-win-work` 系，只进 gitignored `.env`。
- enroll 完成后物理机与容器工位走完全相同的接口（同一账户 autostart 守护 + SSH 代理命名管道）。

## 7. 接口面（playgroup CLI）

```
playgroup list                        # 列出工位（读 registry）
playgroup create [--version win11]    # 容器工位生命周期
playgroup destroy <id>
playgroup enroll --host --user --pass # 物理机纳管
playgroup exec  <id> -- <命令>        # SSH/PowerShell 文本通道
playgroup drive <id> -- <MCP调用>     # cua-driver 结构化 GUI 通道
                                      #   默认 --text-only（无障碍树）
                                      #   截图按需显式索取
playgroup describe --json             # manifest + 活性校验（插件探测用）
```

- 全部命令无状态：verify runner 可直接脚本化调用；agent 交互走同一命令集。
- 凭据从 `.env`（0600）读取，缺项 fail-loud（沿 tests/integration 惯例）。

## 8. 可选插件契约（fenix 零硬依赖）

**原则：fenix 单独部署时一切照旧。现状的 win-vm / 手动 dockur / RDP 截图通道就是基线车道；playgroup 永远是增强，不是前提。**

- **探测契约**：playgroup 安装后落固定位置 registry `~/.fenix-playgroup/registry.json`（0600），内容 manifest `{ schema_version, playgroup_version, endpoints, capabilities: { cli, driver_text_only, viewer } }`；CLI `playgroup describe --json` 输出同一 manifest 并做活性校验。
- **Skill 面**：`fenix-playgroup` skill 作为可选安装件：需要桌面工位时先读 registry（零依赖）→ 命中走统一接口；未命中/版本不符回退基线车道（win-vm skill 原样保留为回退路径）。fenix 核心 SPEC 流程/实现/verify 车道对 playgroup 零感知。
- **Dashboard 面**：fenix-dashboard 新增 playgroup 数据模块，条件探测 registry——有则渲染工位面板（状态卡 + 8006 iframe 实况 + 操作日志），无则整块隐藏（沿 dashboard 条件模块既有风格）。
- **dsh web 面**：v1 只预留位置，v1.1 再做（优先级让位容器 + 物理机本体）。

## 9. Dashboard 面板

- 工位状态卡：端点列表、SSH 可达性、driver 版本、最近操作摘要。
- 实况 iframe：内嵌 dockur 8006 web viewer（定位 = 安装期/旁观观看，日常操作走 CLI/driver 文本通道，不靠看屏驱动 agent）。
- 操作日志：playgroup 命令调用 JSONL 追加式日志，面板展示时间线。

## 10. 两种消费形态

| 形态 | 入口 | 特征 |
|---|---|---|
| verify runner 无人值守 | 直接调 `playgroup exec/drive` | SPEC 实现车道与验证车道脚本化；无需 agent 在环 |
| fenix agent 交互 | `fenix-playgroup` skill | agent 会话内探测 registry 后使用；GUI 默认无障碍树文本 |

## 11. 验收标准（两遍制）

1. **功能遍**：fenix agent 用新接口在容器工位跑通「装客户端 → 配下载源 → 触发更新 → 复现失败现象」全流程，dashboard 全程可见；物理机 enroll 全自动成功且同接口可用。
2. **计时遍**：跑通后重做一遍纯计时（无人为打断），对比 2026-11-28 基线段（session-d8bd2d88，11-28 17:24 起 dockur 实战段；提取时剔除人工等待空闲，只取 agent 操作窗口）。指标与提议目标：
   - 墙钟时间（agent 操作窗口）≥ 3×；
   - 工具调用轮次 ≥ 3×；
   - token 总消耗 ≥ 5×。
   - 实现时以基线段实测数字校准目标，SPEC 中以实测为准修订。

## 12. 里程碑

- **M1 spike**：dockur 内置磁盘直引导验证（派生镜像可行性）+ 容器工位 provisioning 跑通（SSH 可连、固定凭据生效）。
- **M2**：playgroup CLI + drive MCP over SSH + `--text-only` 通道 + 物理机 enroll（靶机 192.168.20.119）。
- **M3**：dashboard playgroup 面板 + `fenix-playgroup` skill（探测/回退）+ registry 契约。
- **M4**：双遍验收（功能 + 计时对比基线）。

## 13. 风险与开放问题

| 风险 | 应对 |
|---|---|
| dockur 派生镜像内置磁盘直引导行为未知 | M1 首个 spike 专项验证；失败则回退「首次启动自动 provisioning」形态 |
| Windows 评估版权：预装镜像公开分发不可 | 限定内部部署（自有机群），不公开发布镜像 |
| 物理机 RDP alternate shell 被组策略拦截 | 备选 WinRM（若可用）或一次性人工辅助 enroll，之后全自动 |
| cua 不能注入提权窗口 | 测试场景设计避开 UAC 提权窗口 |
| 8006 观看体验不如 RDP 流畅 | 定位仅「安装期/旁观观看」，操作不依赖看屏 |
