## Deliverables

```yaml
- path: core/self_update.py
  kind: modify
- path: core/self_update_apply.py
  kind: modify
- path: tests/test_self_update.py
  kind: modify
- path: tests/test_self_update_apply.py
  kind: modify
- path: docs/help/reference/09-config.md
  kind: modify
- path: docs/help/en/reference/09-config.md
  kind: modify
- path: docs/help/runbooks/13-self-update.md
  kind: modify
- path: docs/help/en/runbooks/13-self-update.md
  kind: modify
- path: docs/help/runbooks/19-upgrade-migration.md
  kind: modify
- path: docs/help/en/runbooks/19-upgrade-migration.md
  kind: modify
```

> 实现前先读 `design.md` D1–D8 与 `specs/auto-update/spec.md` 的 MODIFIED 两条需求全文（含既有场景，MUST NOT 丢）。`core/dashboard` 更新卡与 `bin/fenix_update.py` 零改动（只消费 detail / 新结果段）。

## 1. 配置面

- [x] 1.1 core/self_update.py：`UpdateConfig` 新增 `plugins_auto_register_new: bool = True`；`load_update_config` 读取 `update.plugins.auto_register_new` 子段键，经 `_coerce_bool` 归一（非布尔/缺省回退 `True`），`update.plugins` 段缺失或非 dict 时回退缺省不报错
- [x] 1.2 tests/test_self_update.py：新增用例——键缺省 → True；显式 `false` → False；字符串 `"no"` / 数字 / `plugins` 段非 dict → 回退 True；既有 `enabled` / `interval_hours` / `mirror` 用例零回归

## 2. 新发布插件判定与注册（编排）

- [x] 2.1 core/self_update_apply.py：新增 `_plugins_in_root(root) -> dict[str, str]`（顶层含 `package.json` 的目录 → `{package name: dirname}`）与 `_new_plugins_for_profile(new_root, old_root) -> dict | None`（差集：新根有、旧根无；旧根目录不存在返回 `None`），模块级函数、纯路径操作、可直测
- [x] 2.2 core/self_update_apply.py `update_plugins`：在逐 profile 重注册与 desktop 挂接之后、旧根清理之前，新增「新发布插件自动注册」步——配置 `plugins_auto_register_new` 为 True 时，遍历所有含 ≥1 个 fenix `link:`（指向任一 `dsh-plugins-<tag>` 版本根，含旧根或新根；`_profile_fenix_links` 会把指向新根的 link 归 foreign，判定须按 design D3 口径另行分拣）的非 desktop profile；整边 skip 门（现 `if not lagging: return skipped`）扩展为「无滞后且无 profile 缺新插件（差集基线根在盘）」才跳过，扩门放行时 `expected_new_root` 已在盘则跳过下载/就位直接复用；差集基线按 design D3 回落口径取（该 profile 当前根 == 新根时回落盘上版本号更小的最新版本根，盘上无则按旧根缺失注明），剔除已在 `dependencies` 的包后逐个串行 `dsh plugin --profile <P> add link:<新根>/<dirname>` + `verify_plugin_exports`，plain 型（插件 package.json 未声明 `dsh.bundle`）add 后确保 profile `cordis.patch.yml` 顶层 `- insert:` 条目在场（容器键形态、按 id 去重）；成功进 `registered`、失败进 `failed`，任何失败 MUST NOT raise、MUST NOT 影响既有 `rebind_detail` / `errors` 语义
- [x] 2.3 core/self_update_apply.py `update_plugins` 结果段：`seg["new_plugins"] = {"registered": [{profile, plugin, target}], "failed": [{profile, plugin, error}]}`（仅注册步执行时写入；配置关闭时不写该键）；`detail` 追加人读摘要——已注册新插件逐条 `新发布插件已注册：<profile>/<plugin> → <target>`、失败逐条 `新发布插件注册失败：<profile>/<plugin>：<error>`、旧根缺失 `/<profile>：旧版本根缺失，无法判定新发布插件`，并在有已注册项时追加 `需重启 dsh web / 完全退出桌面版（含托盘）后加载新插件`
- [x] 2.4 tests/test_self_update_apply.py：新增用例覆盖 specs 全部场景——新发布插件自动注册（v0.1.11→v0.1.12 含 pinned-tabs；断言 add 调用参数、exports 验证、`new_plugins.registered` 形状）/ 旧根有但未注册不扩权 / 单插件 add 失败（桩返回 `incompatible-version`）不阻断且段 `success`、`failed` 落账 / 配置关闭不执行且无 `new_plugins` 键 / 中断后幂等补注册（profile 已不落后、缺新插件：补注册且既有 10 个插件零 remove/add，并断言未触发 zip 下载与就位 rename——复用盘上新根）/ 全部 profile 已不落后但缺新插件时整边不被 skip 门拦截 / plain 型新插件 add 后 `cordis.patch.yml` `- insert:` 条目补齐且重复执行不重复 / 旧根缺失跳过并注明 / 两个新插件时 add 调用严格串行（按调用序断言，无交错）/ 无 fenix link 的 profile 零触碰 / 旧根清理仍按既有保留判定（新插件注册失败不改变清理结论）

## 3. desktop 补条目

- [x] 3.1 core/self_update_apply.py `rebind_desktop_profile`：重建链接前按同一差集口径（`_new_plugins_for_profile`）把缺失的新发布插件补进 desktop 装配三件套——bundle 型（新根内该插件 package.json 声明 `dsh.bundle`）追加 `dependencies` link 条目（`link:<新根>/<dirname>`）与 `dsh.profile.bundles` 数组条目，plain 型追加 `dependencies` 与 `cordis.patch.yml` 顶层 `- insert:` 条目（`{id: <name>, name: <name>}`，容器键形态；bundle 型禁入 insert 防双重装载）；各自按 id/名去重保证重复执行幂等；新插件条目纳入 pnpm 重建清单（junction 生成）；旧根缺失时跳过追加不报错；pnpm 重建路径与失败软化（不阻断、下次重试）保持不变
- [x] 3.2 tests/test_self_update_apply.py：desktop 桩夹具补 `package.json`（含 `dsh.profile.bundles` 数组）与 `cordis.patch.yml`——bundle 型新插件依赖与 bundles 条目被追加 / plain 型新插件 insert 条目被追加 / 已存在不重复 / bundle 型不进 insert / 旧根缺失不追加 / 既有 `test_rebind_*` 用例零回归

## 4. 帮助文档

- [x] 4.1 按 `/fenix-docs` 修订 `docs/help/reference/09-config.md` 与英文覆盖层：`update` 段新增 `plugins.auto_register_new`（缺省 true、语义、关闭后行为、非布尔回退），中英同批
- [x] 4.2 按 `/fenix-docs` 修订 `docs/help/runbooks/19-upgrade-migration.md` 与英文覆盖层：插件更新流程补「新发布插件自动注册」步骤、判定口径（旧根有但未装的不补）、desktop 补条目、结果段 `new_plugins` 与重启提示；中英同批
- [x] 4.3 按 `/fenix-docs` 修订 `docs/help/runbooks/13-self-update.md` 与英文覆盖层：常见问题新增「更新后新插件未加载」——先看 `status.json` 的 `apply.plugins.new_plugins`（registered / failed / 旧根缺失注明），再确认已重启 dsh web / 完全退出桌面版，最后看 `dsh plugin --profile <P> list`；中英同批
- [x] 4.4 重生成 `docs/help/llms.txt` 与 `manifest.json`，跑 `scripts/docs_lint.py` 全绿

## 5. 回归验证

- [x] 5.1 `python3 -m pytest tests/test_self_update.py tests/test_self_update_apply.py -q` 全绿；再跑 `tests/test_self_update_rescue*.py`（如存在）确认救援链路不受新步影响

## 验证修复（原地打回第 1 轮）

- [x] 先复核失败有效性：逐条核对 `spec/changes/add-auto-register-new-plugins/verification-report.md` 中失败场景的期望断言（状态字面量/选择器/前置数据）与产品实际行为是否相符——断言与产品不符属场景缺陷，修场景文件；确属产品行为不符才修产品代码
- [x] 按复核结论修复：场景缺陷改场景文件，真实产品 Bug 改产品代码
- [x] 修复后重跑验证确认通过
- 派单失败指纹（受理比对基线）：new-plugin-old-root-missing-skip-without-guess=0186595ad08e、new-plugin-desktop-bundle-entry=4999cb3c4717
- 修复申报探针义务（judge-repair-claim-gate）：product 修复申报前MUST 对被修场景做最小真机探针（针对修复后产物——重建/重载后实例或构建，不得对未加载修复的旧实例取证），并按 .fenix-run-result.json `verification.repair_probe` 字段（scenario_id/fingerprint/matches_dispatch）附探针签名与上述派单指纹的一致性标注；探针复现派单指纹不得申报成功（受理指纹门将拒收）
