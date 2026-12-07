# dsh-web workspace registry 数字时间戳打崩 workspace 域（已修复）

## 结论

dsh-workspace v2 的 `<dsh_home>/storages/workspace.json` 记录 schema 要求 `createdAt`/`updatedAt` 为 **ISO-8601 字符串**（毫秒精度，如 `2026-12-06T14:35:07.248Z`）。写入数字毫秒（`Date.now()` / `timestamp()*1000` 形态）的记录会让 `DomainFacility.open` 在 Zod 校验阶段抛 `DomainError`，整个 dsh-workspace 插件初始化失败 → `workspaceRegistry` 服务不发布 → `dsh-api-session-controller`、`dsh-api-workspace-controller`、`dsh-client-ui-deliverables` 全部 pending（日志签名 `dsh: warning: 4 entries did not activate`）。

用户可见症状（2026-12-06 实证）：会话列表全空（**数据未丢**，registry 行与 sessions/ 目录完好）+ 新建工作区报 `typert gateway: directoryPicker/list: active Service "directoryPickerController" is unavailable`（该控制器由 workspace-controller 提供，随域挂起）。

触发源：NVMe bind 迁移（`/root/*` → `/mnt/docker-nvme/root/*`）后安装的 `ExecStartPre/ExecStopPost` 钩子 `/usr/local/lib/dsh-fix-workspaces.sh`（drop-in `/etc/systemd/system/dsh-web.service.d/override.conf`）在兜底建行（`ws-fixed-*` 键）与旧条目原地改写两处写数字时间戳。已就地修复为 ISO 字符串（沙箱双路径验证）；registry 存量 2 条坏记录已修（备份 `workspace.json.bak-fix-20261206-235202`）。

## 判别要点（同型故障速查）

- 启动日志 `dsh: warning: N entries did not activate` + `workspace (...dsh-workspace): DomainError: stored record '<id>' does not match its schema` = registry 记录级 schema 违例，非 dsh 自身缺陷。
- 修复姿势：`systemctl stop dsh-web`（防 last-completion-wins 覆盖）→ 备份 workspace.json → 违例字段改 ISO 字符串 → start。勿删 `ws-fixed-*` 行（其 sessionIds 承载真实会话归桶，删行只会让会话落未分组）。
- dsh-web 日志 `/var/log/dsh-web.log` 无时间戳行，跨实例排查以 `dsh web: http://...token=` ready 行分段。
- 附带发现（未修）：`fenix-dsh-session-grouper@0.1.0` 每次启动被禁用（要求 dsh-session/persistence/workspace 0.2.0-rc.2 精确版本，runtime 0.2.2-rc.5），需 `dsh plugin allow-version` 豁免或升级插件，与本次故障无关。
