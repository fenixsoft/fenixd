## Context

`core/self_update_apply.py::update_plugins`（add-auto-update design D6）的插件更新分支是「zip 校验 → 同级新目录 → 逐 profile 重注册 → exports 验证」。重注册遍历的是各 profile `package.json` 中**已经存在**、指向旧版本根的 `link:` 依赖（`_profile_fenix_links` 分拣出的 `rebind` 列表）；desktop 由 `rebind_desktop_profile` 重建到新版本根的链接（2026-11-30 用户裁决后编排内自动调用）。整条链路没有任何「把 profile 里原本没有的插件加进去」的路径。

实证缺口（2026-12-21）：dsh-plugins v0.1.12 首次携带 `fenix-dsh-pinned-tabs`。用户另一台机器一键更新后，chat-polish 等 10 个已注册插件全部重绑到 `dsh-plugins-v0.1.12`，pinned-tabs 却从未进入 profile——用户看到 chat-polish 新渲染的「固定页签栏空态」开关却不见页签栏，被迫手敲 `dsh plugin add`。

约束：
- `dsh plugin add` 对 profile `package.json` 是「读-加-写回」，MUST 串行（install.md 勘误 C5：并发 add 互相覆盖丢条目）。
- 旧根清理在重注册之后执行，且以「引用该根的 profile 均已重注册」为放行判定——新插件注册步必须排在旧根清理之前（依赖旧根做新旧差集）。
- 各 profile 可能停在不同旧版本根（`old_version_roots`），「新发布」必须按 profile 各自的旧根判定。
- `_run_dsh` 是测试可桩的 dsh CLI 调用面；`verify_plugin_exports` 是既有 exports 验证器，复用不另造。
- 不引入第三方依赖（stdlib + 既有 core 模块，add-auto-update design D1）。

## Goals / Non-Goals

**Goals:**
- 一键更新后，本版新发布的插件自动进入每个「已启用 fenix 插件」的 profile，用户零手工命令。
- 尊重既有取舍：只注册「相对该 profile 旧根为新」的插件，旧根里有但用户没装的保持不装。
- 新插件是附加项：任何单个失败都不拖垮框架换装与其余插件更新，失败可观测。
- 中断可恢复：上轮重注册后、新插件注册前被杀，下轮补齐。
- 用户可一键关闭（配置）。

**Non-Goals:**
- 不为「旧根有但未注册」的插件提供批量补装入口。
- 不改 dashboard 更新卡 API 形状（只消费 `detail` 文案与新增结果段）。
- 不自动重启 dsh web / 桌面版（Electron 退出含托盘需用户在场），只在结果中提示。
- 不改检查侧（`run_check`）与版本发现。

## Decisions

### D1 「新发布」判定 = 新版本根插件集合 − 该 profile 旧版本根插件集合

插件集合口径 = 版本根下顶层含 `package.json` 的目录（与 release.yml Package 步、`should_release.sh`、`gen_plugin_docs.py` 同口径）；身份 = `package.json` 的 `name`，link 路径用目录名。
备选 ①「新根有、profile 依赖没有」全部补装——否决：会把用户刻意没装的旧插件一并塞进去（借更新扩权）。
备选 ② 由 Release notes / 清单文件声明本版新增——否决：制品里没有结构化清单源，release notes 非结构化且 `generate_release_notes` 不可控。
差集口径天然满足「只补本版新增」且零外部依赖。

### D2 执行位置：重注册之后、旧根清理之前；按 profile 各自旧根判定

旧根尚在才能做差集；排在清理前也保证新插件注册失败时不会因旧根已被删而让用户两头落空。`old_version_roots[pname]` 提供每 profile 的旧根；旧根目录不存在（已被历史清理）→ 该 profile 跳过并注明，不猜。

### D3 目标 profile 集合 = 所有含 ≥1 个 fenix link 的非 desktop profile（含「已不落后」者）

重注册循环只处理 `lagging` 的 profile；新插件步必须独立遍历，否则上轮「重注册成功、新插件注册前中断」的 profile 永远补不上（它已不落后，下轮被重注册循环跳过）。幂等由「已在 profile 依赖中则跳过」保证——零 remove/add churn。无任何 fenix link 的 profile（如 `headless`）零触碰。

### D4 失败隔离：新插件 add 失败记录不抛

重注册失败会 `raise ApplyError("plugins", ...)`（既有语义：旧根可能已部分解绑，必须整体失败让人看到）。新插件是附加项，语义不同：add 失败（`incompatible-version` / `already-installed` / exports 缺件）只进 `new_plugins.failed`，更新整体仍 `success`。已 add 成功但 exports 验证缺件的，同样记 failed（profile 已含该插件，由用户决定保留或移除，结果里说清楚）。

### D5 desktop：在 `rebind_desktop_profile` 内补 entries

desktop 的插件集合不是 `package.json` 依赖而是 `cordis.patch.yml` entries（link 指向版本根本身，entries 逐插件 id/name）。沿同一差集口径，在重建链接前把缺失的新插件条目追加进 entries（按 id 去重），pnpm 重建路径与失败软化（不阻断、下次重试）保持不变。

### D6 配置键 `update.plugins.auto_register_new`（缺省 true）

作为 `update:` 段下首个子段 `plugins:` 的键；读侧 `_coerce_bool`（非布尔回退缺省），与 `enabled` 同口径。`UpdateConfig` 新增扁平字段 `plugins_auto_register_new: bool = True`。缺省开：用户裁决「不能让用户手动执行命令」；关是给「我的 profile 我自己做主」的用户的逃生门。

### D7 结果形状：`new_plugins: {registered, failed}` + detail 人读摘要

`registered: [{profile, plugin, target}]`、`failed: [{profile, plugin, error}]`（列表元素为 dict，便于 dashboard/CLI 解析与审计留痕复用）。`detail` 追加「新发布插件已注册：web/fenix-dsh-pinned-tabs → <target>」与「需重启 dsh web / 完全退出桌面版（含托盘）后加载」。配置关闭时不写 `new_plugins` 段。

### D8 串行执行

沿既有 `for pdir in profile_entries` 单循环逐个 `dsh plugin add`，MUST NOT 并发（C5）。测试断言调用顺序严格串行。

## Risks / Trade-offs

- [新插件与该机器 dsh 版本门冲突（`incompatible-version`）] → 记入 `failed` 且不阻断更新；版本门策略由 dsh-plugins 仓的 engines 口径决定（2026-12-21 起只设下限），本仓不做自动放行。
- [用户不想要某新插件] → 配置总开关关闭；或注册后 `dsh plugin remove` 一次即可（下轮因「已在/已不在旧根」口径不会再塞回——差集以旧根为基，新根里它仍在，下一版若旧根变成含它的 v0.1.12 则不再算新）。
- [差集把「旧根被清理后重装」误判为新] → 旧根缺失一律跳过不猜（D2）。
- [desktop entries 写坏] → 既有「原子写 + pnpm 失败回报」路径覆盖；追加前按 id 去重。
- [dsh web 运行中 add 后未重启，用户以为没生效] → detail 显式提示重启；排障文档补「更新后新插件未加载」条目。

## Migration Plan

无迁移：配置缺省开，首次一键更新即生效。回滚：`update.plugins.auto_register_new: false`。

## Open Questions

无。
