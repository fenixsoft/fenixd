# dsh web 会话组织（分组 / 标题 / 归档）

<!-- knowledge: capability=dsh-web-session-organization rev=3
     sources=spec/knowledge/_inbox/done/dsh-web-session-organization.md,spec/archive/2026-11-17-add-dsh-session-title-archive,spec/knowledge/_inbox/done/dsh-session-created-append-gate.md -->

dsh web 对 agent 会话的分组、命名与归档组织规则（上游机制面）——headless run 会话在 dsh web 中的可见性约束。Fenix Harness 侧对这些规则的消费（确定性标题装配 + run 终态归档投递）见 [dsh 会话自动卫生](dsh-session-hygiene.md)。

## 规则

- **分组归属判据（上游限制）**：会话归属工程 workspace 的唯一判据 = 会话记录 cwd 的 realpath **精确等于** workspace 注册路径；无 move API（dsh-workspace README："a session from another directory cannot be moved in"），外部目录会话不能移入。worktree cwd 的 agent 会话恒落「未分组」，Fenix Harness 侧无解；降级补偿 = 确定性标题内嵌工程名 + 终态自动归档隐藏。registry 的 workspace bootstrap 仅首次（`initialized` 标记）。
- **registry 写约束**：registry 位于 `<dsh_home>/storages/workspace.json`（workspace v2：workspaces 表 + global.workspaceIds / archivedSessionIds / pinnedSessionIds / initialized）。dsh-storage-json 无跨进程写锁、last-completion wins——非 web 进程直写 registry 会与 web 进程内存缓存互相覆盖（丢更新、UI 不刷新），headless 侧严禁直写。
- **归档通道**：归档唯一正确姿势 = 经 dsh web HTTP API（API Gateway `/api/remote.mux` WebSocket，`dsh-api-workspace-controller` 的 `workspace.archiveSession`），复用 `@deepseek-ai/` 官方 client SDK、不手搓 WS 帧协议。鉴权凭据 = `<dsh_home>/.credentials.yaml` 的 `records.client-connection.browser-session.payload.secret`（daemon 同主机可读）。归档幂等（已归档按成功）；目标会话仍有活动且无 stopActivity 时 API 报 `workspace/session-active`（可重试类）。web 默认视图（Hide archived）隐藏归档会话；归档会话不可打开、可 Unarchive。
- **标题服务**：dsh-session-title 标题三来源 newest-wins（首条 human message 兜底 / provider / rename()）；limits 三键 `fallbackMaxWords` / `fallbackMaxBytes` / `maxTitleBytes` 全必填无缺省；`rename()` 落 header 且 user 源 pin 住——落为 v4 流 `session/title` 记录（`{"type":"session/title","seq":0,"data":{"title":"…","messageSeqs":[],"source":{"kind":"user"}}}`），`kind=user` 即 pin 态，抑制 dsh-base `session-title-llm` 的 LLM 兜底调度（流中不再出现 `title-llm-request`）；属会话进程自有写路径、无跨进程写风险。fenix profile 的挂载与确定性标题派生见 [dsh 会话自动卫生](dsh-session-hygiene.md)。
- **会话流 append 闸（写时机约束）**：dsh-session 同步派发 `session/created` 监听器期间会话流只读（`announce()` 置 `announcement="dispatching"`，派发循环同步结束置 `complete` 解禁），期间任何 append——含 `session/title` 记录追加——必抛 `session "<id>" cannot append before session/created completes`（装配完好下确定性必败，非竞态）。`session/created` 监听器内禁止同步写会话流，需要落盘的插件（标题、首条消息加工等）须经 `queueMicrotask`（或等价调度）推迟到派发完成后执行。headless 启动序不存在激活竞态：`dsh-headless run()` 先等待插件激活（loader）完成才 `agents.create`→`announce`，监听器注册必然早于事件。fenix bundle 侧标题插件对该闸的兑现见 [dsh 会话自动卫生](dsh-session-hygiene.md)。
- **run 会话落点**：`agent.harness: dsh` 管理工程的 agent run 会话落 `<dsh_home>/sessions/--<cwd路径编码>--/`（目录名仅由 cwd 派生、与标题无关——工程/工作树的语义辨认只看标题）；run 结束后的收尾卫生（终态自动归档）由 [dsh 会话自动卫生](dsh-session-hygiene.md) 承载，run 会话对用户 web 默认视图不可见，工程辨认靠标题。
- **bash 沙箱限制**：本机 bash 沙箱内 `/root/.dsh` 只读（EROFS），裸跑 dsh 会失败；daemon 主进程不受此限。worktree 内测试一律用临时 `DSH_HOME`（隔离纪律见 fenix-dsh-bundle）。

## 代码锚点

无独立实现载体（规则面属 dsh 上游仓库，非本仓代码）；Fenix Harness 消费侧实现锚点见 [dsh 会话自动卫生](dsh-session-hygiene.md)。

## 溯源

- 2026-11-09 dsh-web-session-organization（spec/knowledge/_inbox/done/dsh-web-session-organization.md） — 折叠 dsh web 会话组织侦察结论：分组 cwd 精确匹配判据与无 move API 上游限制、registry 写约束、归档 API 通道与鉴权凭据、标题服务三来源与 limits 必填、bash 沙箱 EROFS 限制；按后写覆盖前写更新当前态（profile 已挂载标题服务、daemon 已实现终态自动归档）
- 2026-11-09 add-dsh-session-title-archive（spec/archive/2026-11-17-add-dsh-session-title-archive/） — Fenix Harness 消费侧规则（标题派生/终态归档投递/重试队列/配置键）整体迁出至 dsh-session-hygiene 页，本页收窄为 dsh 上游规则面并互链
- 2026-11-09 dsh-session-created-append-gate（spec/knowledge/_inbox/done/dsh-session-created-append-gate.md） — 折叠上游机制面：新增会话流 append 闸写时机约束（同步派发期只读、监听器禁同步写须微任务推迟）、headless 启动序无激活竞态；标题服务规则补 session/title v4 记录形态与 kind=user pin 抑制 title-llm 兜底；run 会话落点补目录名仅由 cwd 派生与标题无关
