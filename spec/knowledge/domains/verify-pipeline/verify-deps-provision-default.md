# 验证依赖供给默认模式
<!-- knowledge: capability=verify-deps-provision-default rev=2 sources=spec/archive/2026-09-23-fix-verify-serving-disk-reclaim,spec/knowledge/_inbox/done/hardlink-provision-node-modules-verify-surface.md -->

验证 worktree node_modules 供给的默认模式语义：缺省 hardlink 共享 inode，降级链与界面默认标注三处一致；hardlink 整树副本把主树 gitignored 残留一并带进验证执行根，是扫描类场景守卫假失败面的供给侧来源。

## 现行规则

- 默认模式：verify.yaml 未指定 `deps_mode` 且项目 config 未设 `verify.deps_mode` 时，采用 `hardlink`——以共享 inode 方式供给依赖，每个 serving worktree 不实装一份 `node_modules`。
- 优先级链：`verify.yaml deps_mode` > `config verify.deps_mode` > 代码默认（`hardlink`）；显式声明不受代码默认影响。
- 自动降级：解析为 `hardlink` 但主树对应子目录不存在 `node_modules` 时，供给自动降级为 `prefer-offline`（`npm ci`），不失败。
- 三处默认一致：代码默认、`.fenix/config.template.yaml` 显式列出 `deps_mode: hardlink`、Dashboard 设置页「验证契约」`VerifyPanel` 在配置缺该键时缺省选中 `hardlink` 并在该项标注「默认」；项目 config 已有显式偏好（如 `prefer-offline`）时界面照实选中，不强制回落新默认。
- 整树副本语义：hardlink 供给是主树 `node_modules` 的整树硬链接副本（逐文件 `os.link`、共享 inode、秒级完成），装入 serving worktree 与 verify-snapshot worktree 的同一路径；副本按整树复制，主树树内 gitignored 内容（如前端测试套件遗留的 `.tmp-*` 产物）随同一副本进入验证执行根。
- 残留存续与清理通道：gitignored 残留随供给单向流入、不随实现轮回流清理——实现轮修复只作用于 worktree 侧副本，主树原件长期存续；主树 admin 车道又受删除禁令机械守卫约束（rm/rmtree/unlink/git clean/git worktree remove 全拦截，见 [主树删除禁令](../self-evolution/self-review-delete-guard.md)），没有删除通道——主树散件清理只能走 worktree 车道或人工通道。
- 场景守卫扫描面红线：任何扫描 `core/` 或供给 cwd 子树的场景守卫（`grep -r` 递归、路径存在性断言等）MUST 排除 `node_modules`（如 `--exclude-dir=node_modules`），否则 hardlink 供给注入的 gitignored 残留必然构成假失败面；供给层暂无 `.tmp-*` 测试遗留排除表，防假失败的责任在守卫侧排除。

## 溯源

- 2026-09-23 fix-verify-serving-disk-reclaim（spec/archive/2026-09-23-fix-verify-serving-disk-reclaim） — 依赖供给默认模式定为 hardlink（`prefer-offline` 默认使每个 serving worktree 实装一份 1.6G node_modules，verify-serving 实测占 30G），确立降级链与模板/界面默认标注一致性
- 2026-12-03 hardlink-provision-node-modules-verify-surface（spec/knowledge/_inbox/done/hardlink-provision-node-modules-verify-surface.md） — 折叠 hardlink 整树副本的执行根扫描面：gitignored 残留随供给进执行根且主树侧长期存续（admin 车道无删除通道，清理走 worktree 车道或人工）、扫 `core/` 或供给 cwd 子树的场景守卫 MUST 排除 node_modules，否则必构成假失败面
