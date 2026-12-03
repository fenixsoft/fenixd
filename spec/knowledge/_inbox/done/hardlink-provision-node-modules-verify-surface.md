# 候选知识：deps_mode=hardlink 供给把 gitignored 依赖树带进验证执行根的扫描面

- 日期：2026-12-03（admin run admin-restructure-help-docs-ia-1796266455 实证）
- 类型：排查结论（验证管线 × 场景守卫交互缺陷面）
- 建议归属域：verify-pipeline（serving/provision 或场景环境耦合红线）

## 事实

1. `deps_mode: hardlink`（config.yaml:97 显式配置，DEFAULT_DEPS_MODE 同值）的 `provision_worktree_node_modules`
   把主树 node_modules **整树硬链接副本**装进 exec 快照（serving worktree 与 verify-snapshot worktree 同路径）。
   node_modules 里的 gitignored 历史残留（如前端测试 suite 的 `.tmp-*-test` 产物）随之进入执行根。
2. 任何扫描 `core/`（或供给 cwd 子树）的场景守卫（grep -r、路径断言）都会命中这些非产品内容——
   实证：restructure-help-docs-ia 末轮 cli-stale-paths-zero-hit stale-flat=3 全部来自
   `core/dashboard/static/node_modules/.tmp-*-test` 3 个含重组前旧路径字符串的 bundle（mtime 早于该 spec 修复，
   实现轮修复只清 worktree 侧副本、主树副本存续）。
3. judge env 归因证据门（量测+窗外对照双要件）齐备仍可产生**错误的机制叙述**：本案 judge 把主树
   `git status` 的 3 个未跟踪文件与 h1=3 数字巧合对上，断言「快照携入未跟踪文件」——而 worktree 快照
   结构上不含任何未跟踪文件。分类（env）侥幸正确，但修复方向若按其叙述走（清主树散件）将完全无效。
4. 出口机械面：grant_env_exemption 属人类专属七项执行排除集（admin 直派通道必拒）；
   manual_fixed_reverify（reset_verification）删除清单含冻结对两文件，回填链（持久化集 scenarios.json
   条目无 steps 定义 + 备份同删）有「定义不可恢复弃场景/复辟旧定义」风险；
   revise_scenario_reverify（成对覆盖+清停车+重派）为唯一非破坏性重派通道，且可顺带治愈冻结对撕裂。
5. 主树 admin 车道被 block-main-tree-delete 机械守卫剥夺一切删除通道（rm/rmtree/unlink/git clean/
   git worktree remove 全拦截）——主树散件清理只能在 worktree lane 或人工通道执行。

## 建议规则（供蒸馏采纳）

- 扫 `core/` 或供给 cwd 子树的场景守卫 MUST 带 `--exclude-dir=node_modules`（或供给层排除 `.tmp-*`
  测试遗留），否则 hardlink 供给必然注入假失败面。本次修订（cli-stale-paths-zero-hit）可作模板。
- env 归因的量测证据应锚定**失败现场本身的命中文件清单**（如步骤输出列出命中路径），禁止以
  主树工作区状态清点数字巧合替代（数字对上了 ≠ 机制成立）。
- 快照/serving 供给层可考虑跳过 `.tmp-*` 测试遗留目录（provision 排除表），从源头收窄假失败面。
