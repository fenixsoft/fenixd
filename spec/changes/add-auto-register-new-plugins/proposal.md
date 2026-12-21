## Why

dsh-plugins v0.1.12 首次携带 `fenix-dsh-pinned-tabs`。用户在另一台机器执行一键更新后，已注册的插件（chat-polish 等）全部重绑到新版本根，但 pinned-tabs 从未进入任何 profile——`update_plugins` 的「逐 profile 重注册」只遍历各 profile `package.json` 里**已经存在**的 `link:` 依赖，没有任何代码路径会注册一个 profile 里原本没有的插件。结果：chat-polish v0.1.12 渲染出新的「固定页签栏空态」开关，页签栏却不见，用户被迫手敲 `dsh plugin add`。用户裁决（2026-12-21，见 request.md）：自动更新必须自动注册新插件，不能让用户手动执行命令。

## What Changes

- **插件更新编排新增「新发布插件自动注册」步**（`core/self_update_apply.py::update_plugins`，位于既有逐 profile 重注册之后、旧根清理之前）：对每个**已含 ≥1 个 fenix `link:`** 的非 desktop profile，把「新版本根有、该 profile 旧版本根没有」的插件逐个**串行** `dsh plugin --profile <P> add link:<新根>/<插件目录>`，并复用 `verify_plugin_exports` 验证。
- **desktop profile 同步补新插件**：`rebind_desktop_profile` 在重建版本根链接时按装配三件套补新插件——bundle 型追加 `dependencies` link 与 `dsh.profile.bundles` 数组条目，plain 型追加 `cordis.patch.yml` 顶层 `- insert:` 条目（与 dsh 手册 §4 desktop 分流同口径），不新增第二种写法。
- **判定口径「相对旧根为新」**：只注册旧版本根里不存在的插件；旧根里有但用户从未注册的插件保持不装（尊重既有取舍，不借更新扩权）。
- **失败隔离**：单个插件 add 失败（`incompatible-version` / `already-installed` / exports 缺件等）只记录进结果，不阻断更新、不触发回滚、不影响同 profile 其余插件。
- **结果可观测**：`status.json` 的 `apply.plugins` 段新增 `new_plugins: {registered: [{profile, plugin, target}], failed: [{profile, plugin, error}]}`；`detail` 文案列出已注册的新插件，并提示「需重启 dsh web / 完全退出桌面版（含托盘）后加载」。
- **幂等与中断恢复**：上轮在重注册后、新插件注册前中断 → 下轮对「已不落后」的 profile 仍补注册缺失的新插件；已在 profile 中的插件零 churn。
- **旧根缺失不猜**：该 profile 的旧版本根已不存在（无法判定新旧）→ 不注册、`detail` 注明原因。
- **配置开关**：`update.plugins.auto_register_new`（bool，缺省 `true`），显式 `false` 关闭自动注册（重注册行为不变）。

非目标：不改检查侧（`core/self_update.py` 的 run_check）、不改 dashboard 更新卡的 API 形状（只消费 detail 文案）、不为「旧根有但未注册」的插件提供批量补装入口。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `auto-update`（活跃快照 `spec/archive/2026-12-16-add-auto-update/specs/auto-update/spec.md`）：「dsh-plugins 更新应用」增加新发布插件自动注册要求（判定口径、失败隔离、desktop 补条目、幂等、旧根缺失）；「更新配置面」增加 `update.plugins.auto_register_new` 键。

## Impact

- `core/self_update_apply.py`：`update_plugins`（新增步 + 结果段）、`rebind_desktop_profile`（补 bundles/insert 条目）、新增 `_plugins_in_root` / `_profile_missing_new_plugins` 辅助。
- `core/self_update.py`：`UpdateConfig` 数据类与 `load_update_config` 新增 `plugins.auto_register_new`（缺省 true，非布尔回退缺省，与既有键同口径）。
- `tests/test_self_update_apply.py`、`tests/test_self_update.py`：新增用例（见 specs 场景）。
- `core/dashboard` 更新卡：零改动（透出 detail 文案）；`bin/fenix_update.py`：零改动。
- 配置参考 / 排障 / 升级三篇帮助文档中英同批。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/reference/09-config.md
  - docs/help/en/reference/09-config.md
  - docs/help/runbooks/13-self-update.md
  - docs/help/en/runbooks/13-self-update.md
  - docs/help/runbooks/19-upgrade-migration.md
  - docs/help/en/runbooks/19-upgrade-migration.md
knowledge_pages: []
no_impact: ""
```
