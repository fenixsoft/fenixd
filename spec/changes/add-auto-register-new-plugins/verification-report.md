# 验证报告：add-auto-register-new-plugins

> ⚠️ 本报告由框架于 2026-12-21T09:32:20Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-21T09:28:46.280377+00:00+run-result@mtime1797845523348553281

## 结论：❌ 未通过（Bug Found）

**状态：bug-found — 10/12 场景通过，2 失败，0 错误（2 个真实产品 Bug）**

本轮 12 个场景：10 pass、2 fail（无 warning/error）。两个 fail 场景均为 product-bug 且连续两轮同形态复现，逐断言归因（每场景 2 条失败断言，同根因级联合并为场景级 product-bug）已写回 report.json 与 judge_attribution.json：① major——new-plugin-desktop-bundle-entry：rebind_desktop_profile（core/self_update_apply.py:2355-2365/2407-2417）把 bundles 数组写进字面量扁平键 "dsh.profile"，宿主三份 profile 实测均为嵌套 dsh→profile→bundles 形态，bundle 型新插件桌面版重启不装载（步骤1第88行 status/link 断言已过，仅形态错误）；② minor——new-plugin-old-root-missing-skip-without-guess：整边 skip 门（core/self_update_apply.py:1985-1992）把差集基线缺失折叠为通用「已不新于远端」文案，缺 spec 要求的「旧版本根缺失」注明（skipped/零注册功能面正确）。与上一轮裁决同源同形态，无场景文件缺陷需修复，验证不通过，按 bug-found 打回修复。

| 指标 | 数量 |
| --- | --- |
| 通过 | 10 |
| 失败 | 2 |
| 错误 | 0 |
| 产品 Bug | 2 |
| 本链增量 Token（输入） | 7.12M |
| 本链增量 Token（输出） | 0.12M |


## 真实产品 Bug

### BUG-01（severity=major）· exit_code/output_match

- 关联场景：new-plugin-desktop-bundle-entry
- 描述：rebind_desktop_profile 把 bundle 型新插件的 bundles 数组写进字面量扁平键 "dsh.profile"（{"dsh.profile": {"bundles": [...]}}），宿主真实形态为嵌套 dsh→profile→bundles（本机 /root/.dsh/profiles/{fenix,headless,web}/package.json 三份实测均嵌套，tasks.md 3.1 明确要求 dsh.profile.bundles 数组条目）——bundle 型新插件桌面版读不到 bundles 数组，重启后不装载
- 根因：core/self_update_apply.py:2355-2365 与 2407-2417 用 payload.get('dsh.profile') / payload['dsh.profile'] = _prof 以扁平键读写，未按宿主 package.json 的嵌套形态
- 证据（场景 new-plugin-desktop-bundle-entry 结构化证据，引用）：
  - failed_assertions: [{"type": "exit_code", "selector": "步骤1 run python3 /tmp/fenix_verify_np_dsk_b.py", "expected": 0, "actual": 1}, {"type": "output_match", "selector": "PASS new-plugin-desktop-bundle-entry", "expected": "combined 输出含 PASS 标记", "actual": "Traceback: AssertionError: {..., 'dsh.profile': {'bundles': ['fenix-dsh-pinned-tabs']}}"}]
  - screenshots: []
  - first_failed_step: 步骤1: 内嵌脚本第93行 assert isinstance(bundles, list) 失败（盘面为字面量扁平键 'dsh.profile'，脚本按嵌套 dsh→profile→bundles 取 None）

### BUG-02（severity=minor）· exit_code/output_match

- 关联场景：new-plugin-old-root-missing-skip-without-guess
- 描述：整边 skip 门把「差集基线（更旧版本根）缺失」折叠为通用文案：profile 已指新根且盘上无更旧根时 detail='本地 dsh-plugins v0.1.12 已不新于远端 v0.1.12，跳过插件更新'，缺 proposal.md:13「detail 注明原因」、design.md:51「按旧根缺失口径跳过注明」与 tasks.md 2.3「旧版本根缺失，无法判定新发布插件」要求的注明——skipped/零注册功能面正确，仅可观测性注明缺失
- 根因：core/self_update_apply.py:1985-1992 skip 门扩门判断 p.name in old_version_roots，旧根不在盘的 profile 落 missing_any=False 直接返回通用 skipped 文案，未实现旧根缺失注明分支
- 证据（场景 new-plugin-old-root-missing-skip-without-guess 结构化证据，引用）：
  - failed_assertions: [{"type": "exit_code", "selector": "步骤1 run python3 /tmp/fenix_verify_np_noroot.py", "expected": 0, "actual": 1}, {"type": "output_match", "selector": "PASS new-plugin-old-root-missing-skip-without-guess", "expected": "combined 输出含 PASS 标记", "actual": "Traceback: AssertionError: {'status': 'skipped', 'detail': '本地 dsh-plugins v0.1.12 已不新于远端 v0.1.12，跳过插件更新'}"}]
  - screenshots: []
  - first_failed_step: 步骤1: 内嵌脚本第102行 assert "旧版本根缺失" in result['detail'] 失败（web 已指新根且盘上无更旧根时 detail 未注明旧版本根缺失）


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| new-plugin-auto-register-basic | 新发布插件自动注册主流程：v0.1.11→v0.1.12，web profile 含 2 个指向旧根的 fenix link，新根新增 bundle 型 fenix-dsh-pinned-tabs；重注册完成后 pinned-tabs 被串行 add 进 profile 且排在既有插件重注册之后，new_plugins.registered 形状精确，detail 列出已注册新插件并提示重启（specs/auto-update/spec.md「Scenario: 新发布插件自动注册」；被测 core/self_update_apply.py::update_plugins）。link: 依赖协议为 CLI 编排概念非 UI 元素，本场景纯编排验证无页面交互。 | pass | 0/2 | - |
| new-plugin-no-expansion-for-unregistered | 判定口径「相对旧根为新」：旧根含用户从未注册的 fenix-dsh-brand-fenix 且本次仍在新根中，更新不得借机扩权注册它，只有本版新增的 pinned-tabs 进 registered（specs/auto-update/spec.md「Scenario: 旧根有但未注册的插件不借更新扩权」；被测 update_plugins 差集判定）。 | pass | 0/2 | - |
| new-plugin-add-failure-isolated | 失败隔离：pinned-tabs 的 add 以 incompatible-version 失败时只记 new_plugins.failed，插件更新段整体 success，既有插件重注册不受影响（specs/auto-update/spec.md「Scenario: 单个新插件注册失败不阻断更新」；被测 update_plugins 失败分流）。 | pass | 0/2 | - |
| new-plugin-exports-missing-recorded-failed | add 成功但 exports 验证缺件的新插件同样记入 new_plugins.failed 且不阻断更新（design D4；specs/auto-update/spec.md「Scenario: 单个新插件注册失败不阻断更新」的 exports 缺件分支；被测 update_plugins + verify_plugin_exports 衔接）。 | pass | 0/2 | - |
| new-plugin-config-off-skips-step | 配置关闭：UpdateConfig(plugins_auto_register_new=False) 时跳过新插件注册步，无 new_plugins 段、detail 无新插件条目与重启提示，重注册照常（specs/auto-update/spec.md「Scenario: 配置关闭自动注册」；被测 update_plugins 开关门 + UpdateConfig 新字段）。 | pass | 0/2 | - |
| new-plugin-config-default-and-coerce | 配置面三态：update.plugins.auto_register_new 键缺省按 true、非布尔值（如字符串 "no"）回退缺省 true、显式 false 生效为 false，load_update_config 不报错（specs/auto-update/spec.md「Scenario: 非布尔值回退缺省」「Scenario: 关闭新插件自动注册」；被测 core/self_update.py::load_update_config + UpdateConfig.plugins_auto_register_new）。 | pass | 0/2 | - |
| new-plugin-resume-after-interrupt-idempotent | 中断恢复幂等：上轮重注册后、新插件注册前中断（web 已指新根、缺 pinned-tabs、旧根 v0.1.11 仍在盘），本轮整边 skip 门放行并复用盘上新根（零下载零解压），补注册 pinned-tabs 且对已在 profile 的插件零 remove/add churn；第二轮（新插件已在依赖中）整边 skipped 零 dsh 调用（specs/auto-update/spec.md「Scenario: 中断后幂等补注册」；design D3 两道门；被测 update_plugins skip 门扩展与差集基线回落）。 | pass | 0/2 | - |
| new-plugin-old-root-missing-skip-without-guess | 旧根缺失不猜：profile 已指向新根而盘上无任何更旧版本根（差集基线不可判）时，不为该 profile 注册任何插件并注明旧版本根缺失，整边 skipped（specs/auto-update/spec.md「Scenario: 旧根缺失不猜」；design D2；被测 update_plugins 差集基线回落失败分支）。 | failed（已修正） | 2/2 | product-bug |
| new-plugin-desktop-bundle-entry | desktop profile 补 bundle 型新插件：rebind_desktop_profile 按装配三件套追加 dependencies link（指新根）与 package.json 的 dsh.profile.bundles 数组条目（按名去重），bundle 型禁入 cordis.patch.yml insert，新插件纳入既有 pnpm 重建清单，重复执行不产生重复条目（specs/auto-update/spec.md「Scenario: desktop 补新插件条目」；design D5；被测 core/self_update_apply.py::rebind_desktop_profile）。 | failed（已修正） | 2/2 | product-bug |
| new-plugin-desktop-plain-insert-entry | desktop profile 补 plain 型新插件（插件 package.json 未声明 dsh.bundle）：追加 dependencies link 与 cordis.patch.yml 顶层 - insert: 条目（容器键形态），不进 dsh.profile.bundles 数组，重复执行 insert 条目幂等去重（specs/auto-update/spec.md「Scenario: desktop 补新插件条目」plain 分支；design D5；被测 rebind_desktop_profile）。 | pass | 0/2 | - |
| new-plugin-cli-plain-insert-entry | CLI profile 的 plain 型新插件装载面：dsh plugin add 不会写 cordis.patch.yml，update_plugins 注册 plain 型新插件后 MUST 确保 profile cordis.patch.yml 顶层 - insert: 条目在场（容器键形态、幂等去重）（design D3 装载面分流；specs/auto-update/spec.md「Scenario: 新发布插件自动注册」装载要求；被测 update_plugins 新插件步 plain 分支）。 | pass | 0/2 | - |
| new-plugin-status-json-observability | 结果可观测端到端：run_apply_orchestration 全编排（框架 v0.1.7→v0.1.8 + 插件 v0.1.11→v0.1.12 双边）成功后，status.json 透出 plugins.new_plugins 段且 detail 含已注册新插件与重启提示（specs/auto-update/spec.md 结果段透出要求；proposal 结果可观测；被测 run_apply_orchestration 终态写点 + update_plugins 返回段）。 | pass | 0/2 | - |


## 断言级豁免清单

以下失败断言被归类为非产品缺陷（不记产品 Bug），逐条列出供人工复核豁免是否掩盖真实缺陷（场景级一句话归因不足以复核）。

无非 product-bug 的被豁免失败断言。

## 本轮场景集变更

场景集与持久化集一致，无变更。

