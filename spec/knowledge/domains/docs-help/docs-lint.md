# 帮助文档机械检查器（docs lint）

<!-- knowledge: capability=docs-lint rev=3
     sources=spec/changes/expand-help-docs-coverage-ux,spec/changes/rewrite-help-docs-for-users -->

`scripts/docs_lint.py` 对 `docs/help/` 全库执行的机械检查链：把裂图断链、锚点失效、图片缺失、数值口径双写漂移这类文档劣化固化为测试门，防止开发过程中再犯。检查随 pytest full-suite 执行（`tests/test_docs_lint.py` 包装同一 `run_lint` 入口），独立运行 `scripts/docs_lint.py` 脚本（python3 入口）输出同款违规明细（文件路径 + 行号 + 违规描述，任一违规非零退出）。

## 规则

- 八项检查：① 相对链接解析（`.md` 相对链接以当前文档所在目录为基解析，与帮助中心前端页内导航同口径；`docs/help/` 内目标须真实存在；无 `../` 前缀的仓库根相对写法（如 `spec/knowledge/…`，2026-12-17 用户指令中英文稿统一此写法）按仓库根解析，`en/` 稿的 `../` 式越界链接按中文稿位置解析；解析后落在仓库根内且目标存在的 `.md` 放行——覆盖 help 指向 `spec/knowledge/` 能力页的仓库相对链接；越出仓库根或目标不存在仍报违规）；② 锚点解析（`#锚点` 须在目标文档标题 slug 集合中，含跨文档 `doc.md#anchor` 与纯页内 `#anchor` 两形态）；③ 图片在场（`![...](相对路径)` 以文档目录为基解析后文件须存在于 `docs/help/` 目录树内）；④ 哨兵值双写检测；⑤ 知识页↔代码一致性（`spec/knowledge/domains/docs-help/` 知识页反引号代码路径 + 全角括注符号清单形态，只校验文件存在与符号名 grep 可检索，**不校验行号**——行号漂移是常态，校验行号会产生持续误报违背「零误报才有人信」）。
- slug 算法（双端同源约定）：GitHub 风格——小写化、去除非字母/数字/空格/连字符/下划线字符（Unicode 感知、CJK 保留）、空白转连字符、剔除后空串回退 `section`、重复标题按出现序追加 `-1/-2…`（**去重计数覆盖全部层级标题**，与渲染管线 h1–h6 共享计数序一致）。lint 侧（`scripts/docs_lint.py` 的 github_slug）与前端（`core/dashboard/static/src/pages/help/helpUtils.ts` `githubSlug`）两侧实现同算法；围栏代码块与缩进≥4 代码块内的 `#` 行不参与标题判定。两端一致性由「lint 对全库零违规」基线回归兜底：前端 slug 行为变化会使既有锚点检查立即失败。
- ⑥ 可读性与读者身份（rewrite-help-docs-for-users，对 `docs/help/` 全部 `.md` 代码围栏与缩进≥4 代码块之外逐行执行；输出形态与既有检查一致：文件路径 + 行号 + 规则名 + 命中片段；每条规则独立可调用判定函数，输入行文本与豁免标志、输出命中列表）：

  | 规则 | 判定 | 豁免 |
  |---|---|---|
  | R1 规范语言 | 词边界匹配 `MUST NOT` / `MUST` / `SHALL` / `SHOULD NOT` / `SHOULD` / `REQUIRED`（ASCII 标识符边界，紧邻中文也命中） | 无 |
  | R2 源码行号锚 | 反引号内以 `:` 或 `L` 开头紧跟 2–5 位数字的 token（`:4126` / `L4126`）；以及 `[\w./-]+\.(py\|ts\|tsx\|js\|mjs):\d+` 形态 | 无 |
  | R3 内部 SPEC slug | `(add\|remove\|restructure\|expand\|revise\|redesign\|interrupt\|refactor)(-[a-z0-9]+){2,}`；`evo-`、`fix-<name>`、`fix-cr-*` 不命中 | 无 |
  | R4 私有符号 | 反引号内以 `_` 开头的标识符（如 `_recovery_resume`） | `reference/`、`CHANGELOG.md` |
  | R5 源码模块路径 | 反引号内以 `core/`、`tests/`、`scripts/` 开头的路径（`bin/` 为用户 CLI 不命中） | `reference/`、`CHANGELOG.md` |

  豁免判定以文档相对 `docs/help/` 的路径首段 / 文件名为准。**零违规基线**：第⑥项上线时对全库零违规；任何后续让第⑥项失败的 help 改动必须在同一轮修掉。判定函数：`check_r1_spec_language` / `check_r2_line_anchor` / `check_r3_internal_slug` / `check_r4_private_symbol` / `check_r5_source_path`（签名 `(line, exempt=False) -> list[str]`），规则表与豁免判定见 `is_readability_exempt`。
- ⑦ 文风（2026-12-16 用户裁决去 AI 味回潮守卫，`check_style(rel, content)` 每篇一调）：行级 S1 破折号「——」（含代码块）/ S2 公式化开头「读完这篇，你能…」/ S3 模板句式（什么时候你会用到、对用户意味着什么、问题是…所以…）逐行报；文档级 S4 粗体前导列表项 > 5 报一条（附条数）、S9 连续单句段落 ≥ 3 报一条（附段数与起始行）；S5–S8 密度（千字）上限 冒号 8 / 括号 6 / 数字前缀名词 1.5 / 三项并列 2，基数为非代码块行剔标题与表格行（与文风指标脚本同口径），正文 < 300 字不判，`reference/`、`runbooks/`、`CHANGELOG.md` 豁免（`is_style_density_exempt`）。零违规基线同第⑥项。
- ⑧ 双语配对（bilingual-help-docs，`check_bilingual_pairs(docs_dir, texts)`，`docs/help/en/` 目录存在时生效）：每篇中文文档（CHANGELOG 豁免）必须有同名 `en/` 英文稿，`en/` 文件必须有中文原稿，且 ATX 标题数一致（漏译小节的机械信号）；既有 ①–⑦ 对 `en/` 同样生效，R4/R5 与 S5–S8 的查阅面豁免按剥掉 `en/` 前缀后的路径继承，S9 切句识别 ASCII `.!?`（后接空白；小数/版本号不切）。
- 零违规基线纪律：lint 对当前全库跑零违规是本检查器上线时的基线事实；任何让 lint 失败的帮助文档改动必须在同一轮修掉（断链/锚点/图片/哨兵/符号/可读性六类），不存在「红着过门」。
- 哨兵双写口径：哨兵 =（正则模式 + 口径描述 + 基准文件）。模式匹配「键名 + 数值口径声明（缺省/默认/模板 + 数字）」的**同行形态**——只拦数值声明双写，放过键名指路与现象举例（FAQ 处置例中的 `shutdown_drain_seconds: 0` 不属口径声明）；基准文件之外的任何命中即违规（基准自身是唯一数值口径单源）。首版哨兵五条：`escalation_cooldown_minutes`（基准 guides/07）、`impl_run_budget` / `max_turns` / `daily_run_limit` / `shutdown_drain_seconds`（基准 reference/09-config）。
- **新数值口径入哨兵是文档任务伴随动作**：新增跨文档引用的数值口径（阈值/预算/秒数）时，若其在既有单源文档之外还有声明形态出现，必须把该键加入 `SENTINELS` 清单（含基准文件指向），或把声明收敛进单源文档；二者择一，不允许「改了口径不登记哨兵」。
- llms.txt --check 同门接入：`scripts/gen_llms_txt.py` 的 `--check` 与覆盖断言用例与 lint 同在 `tests/test_docs_lint.py` 随 full-suite 执行，新增/移除帮助文档未重新生成 llms.txt 时测试失败列出差异；llms.txt 通道口径详见 help-llms-txt 能力页。

## 代码锚点

- 检查器单源：`scripts/docs_lint.py`（run_lint / SENTINELS / github_slug / READABILITY_RULES / check_r1_spec_language / is_readability_exempt）
- pytest 门与覆盖断言：`tests/test_docs_lint.py`
- llms.txt 生成器：`scripts/gen_llms_txt.py`（generate / --check）
- 前端 slug 同源：`core/dashboard/static/src/pages/help/helpUtils.ts`（githubSlug / extractHeadings）

## 相关能力

- **docs-claims（语义防线）**：本检查器守结构存在性（键名在场/链接可达/锚点解析），守不了「值漂移」——文档写下的数值/排序/注册面承诺是否仍与代码一致由 docs-claims 断言测试承载（`tests/test_docs_claims.py`，锚点登记表与扩展棘轮纪律见 docs-claims.md）。分工判据：查「存在吗」找 lint（本页），查「对吗」找 claims；两脚本独立运行面分离（lint 挂收尾自检车道，claims 进 pytest full-suite），知识页交叉引用但不共享代码。

## 溯源

- 2026-12-03 expand-help-docs-coverage-ux（spec/changes/expand-help-docs-coverage-ux/） — 建立本能力：五项检查器（链接/锚点/图片/哨兵/知识页符号）、D6 slug 双端同算法约定与零违规基线、哨兵伴随维护口径、llms.txt --check 同门接入
- 2026-12-16 rewrite-help-docs-for-users（spec/changes/rewrite-help-docs-for-users/） — 五项检查扩为六项：新增第⑥项「可读性与读者身份」五条规则表（R1–R5，R4/R5 豁免 reference/ 与 CHANGELOG.md）、独立判定函数与零违规基线；第 1 项链接检查对落在仓库根内且存在的 `.md` 放行（覆盖指向知识页的能力页链接），越出仓库根或目标不存在仍违规
