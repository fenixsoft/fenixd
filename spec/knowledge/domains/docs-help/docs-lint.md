# 帮助文档机械检查器（docs lint）

<!-- knowledge: capability=docs-lint rev=1
     sources=spec/changes/expand-help-docs-coverage-ux -->

`scripts/docs_lint.py` 对 `docs/help/` 全库执行的机械检查链：把 P0 修掉的裂图断链与 P1 收敛的双写漂移固化为测试门，防止开发过程中再犯。检查随 pytest full-suite 执行（`tests/test_docs_lint.py` 包装同一 `run_lint` 入口），独立运行 `scripts/docs_lint.py` 脚本（python3 入口）输出同款违规明细（文件路径 + 行号 + 违规描述，任一违规非零退出）。

## 规则

- 五项检查：① 相对链接解析（`.md` 相对链接以当前文档所在目录为基解析，与帮助中心前端页内导航同口径；目标须在 `docs/help/` 内真实存在）；② 锚点解析（`#锚点` 须在目标文档标题 slug 集合中，含跨文档 `doc.md#anchor` 与纯页内 `#anchor` 两形态）；③ 图片在场（`![...](相对路径)` 以文档目录为基解析后文件须存在于 `docs/help/` 目录树内）；④ 哨兵值双写检测；⑤ 知识页↔代码一致性（`spec/knowledge/domains/docs-help/` 知识页反引号代码路径 + 全角括注符号清单形态，只校验文件存在与符号名 grep 可检索，**不校验行号**——行号漂移是常态，校验行号会产生持续误报违背「零误报才有人信」）。
- slug 算法（D6 单源约定）：GitHub 风格——小写化、去除非字母/数字/空格/连字符/下划线字符（Unicode 感知、CJK 保留）、空白转连字符、剔除后空串回退 `section`、重复标题按出现序追加 `-1/-2…`（**去重计数覆盖全部层级标题**，与渲染管线 h1–h6 共享计数序一致）。lint 侧（`scripts/docs_lint.py` 的 github_slug）与前端（`core/dashboard/static/src/pages/help/helpUtils.ts` `githubSlug`）两侧实现同算法；围栏代码块与缩进≥4 代码块内的 `#` 行不参与标题判定。两端一致性由「lint 对全库零违规」基线回归兜底：前端 slug 行为变化会使既有锚点检查立即失败。
- 零违规基线纪律：lint 对当前全库跑零违规是本检查器上线时的基线事实；任何让 lint 失败的帮助文档改动必须在同一轮修掉（断链/锚点/图片/哨兵/符号五类），不存在「红着过门」。
- 哨兵双写口径：哨兵 =（正则模式 + 口径描述 + 基准文件）。模式匹配「键名 + 数值口径声明（缺省/默认/模板 + 数字）」的**同行形态**——只拦数值声明双写，放过键名指路与现象举例（FAQ 处置例中的 `shutdown_drain_seconds: 0` 不属口径声明）；基准文件之外的任何命中即违规（基准自身是唯一数值口径单源）。首版哨兵五条：`escalation_cooldown_minutes`（基准 guides/07）、`impl_run_budget` / `max_turns` / `daily_run_limit` / `shutdown_drain_seconds`（基准 reference/09-config）。
- **新数值口径入哨兵是文档任务伴随动作**：新增跨文档引用的数值口径（阈值/预算/秒数）时，若其在既有单源文档之外还有声明形态出现，必须把该键加入 `SENTINELS` 清单（含基准文件指向），或把声明收敛进单源文档；二者择一，不允许「改了口径不登记哨兵」。
- llms.txt 通道接入点：`scripts/gen_llms_txt.py --check` 与 lint 同在 `tests/test_docs_lint.py` 随 full-suite 执行——新增/移除帮助文档未重新生成 llms.txt 时测试失败列出差异；简介取 README 分组目录表（单源，不维护第二份描述），表外根级文档走生成器内置固定简介兜底；收录口径排除 `images/`、`CHANGELOG.md`、`llms.txt` 自身。

## 代码锚点

- 检查器单源：`scripts/docs_lint.py`（run_lint / SENTINELS / github_slug）
- pytest 门与覆盖断言：`tests/test_docs_lint.py`
- llms.txt 生成器：`scripts/gen_llms_txt.py`（generate / --check）
- 前端 slug 同源：`core/dashboard/static/src/pages/help/helpUtils.ts`（githubSlug / extractHeadings）

## 相关能力

- **docs-claims（语义防线）**：本检查器守结构存在性（键名在场/链接可达/锚点解析），守不了「值漂移」——文档写下的数值/排序/注册面承诺是否仍与代码一致由 docs-claims 断言测试承载（`tests/test_docs_claims.py`，锚点登记表与扩展棘轮纪律见 docs-claims.md）。分工判据：查「存在吗」找 lint（本页），查「对吗」找 claims；两脚本独立运行面分离（lint 挂收尾自检车道，claims 进 pytest full-suite），知识页交叉引用但不共享代码。

## 溯源

- 2026-12-03 expand-help-docs-coverage-ux（spec/changes/expand-help-docs-coverage-ux/） — 建立本能力：五项检查器（链接/锚点/图片/哨兵/知识页符号）、D6 slug 双端同算法约定与零违规基线、哨兵伴随维护口径、llms.txt --check 同门接入
