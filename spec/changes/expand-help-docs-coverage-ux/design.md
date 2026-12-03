# Design: expand-help-docs-coverage-ux

## Context

P0 止损、P1 分组结构落地后，帮助文档体系进入「覆盖补全 + 防劣化」阶段。本 SPEC 在 P1 的分组 IA（getting-started/guides/reference/runbooks + 根级 README/install）之上新增四章与 CHANGELOG、给帮助中心补齐对标平台标配的四项体验、把 P0/P1 修掉的问题类别固化成机械检查器。

## Goals / Non-Goals

- Goals：四类内容覆盖成篇；帮助中心 TOC/搜索/上下篇/反馈；docs lint 进 full-suite 门；llms.txt 通道；导航双语最小集。
- Non-Goals：反馈数据的消费与告警面（远期）；llms.txt 按角色裁剪视图（远期）；正文完整 i18n（只做界面导航级）；文档站点生成器；反馈反垃圾。

## Decisions

### D1 四新章编号与组归置

全局编号 17-20（P1 后组内编号承自全局号，取未占用段无冲突）：`guides/17-safety-privacy.md`、`reference/18-api-reference.md`、`runbooks/19-upgrade-migration.md`、`guides/20-best-practices.md`。组归置按读者动线：安全面向运行保障（guides，与 07 相邻）、API 是纯参考（reference，与 04 相邻）、升级迁移是运维动作（runbooks，与 13 相邻）、最佳实践是方法指南（guides，与 02/14 相邻）。Alternatives：全部入新立 integrations 组（弃：无归属语义）；为四章单立新组（弃：打破 P1 四组结构）。

19 号吸收 install.md §12 与 12/13 号中升级迁移散点：内容并入 19 号成篇，原位各加一行指向 19 号的互链，install.md 本体不移动不删除（P1 已将其收编为根级附录）。

### D2 搜索：纯前端内存倒排

进入帮助中心时拉取全部文档正文（清单端点一次 + 正文逐篇并发拉取，约 17 篇 × 平均 10KB，一次性内存占用可接受），构建倒排索引：中文按字符 bigram、英文按词边界（\w+）切词；查询词同规则切分后倒排求交，结果按命中数排序，展示文档标题 + 命中小节标题 + 上下文摘录（±40 字符）。Alternatives：后端搜索端点（弃：新增后端面积与请求面，前端方案零后端改动）；引入 lunr/minisearch 依赖（弃：仓库前端零搜索依赖现状，bigram 方案中文效果更好）。标题提取与小节定位复用 TOC 的标题解析工具（前端单一 utils 模块）。

### D3 反馈落盘：.fenix/help_feedback.jsonl

`POST /api/help/feedback` 载荷校验（doc 相对路径必须在 HELP_DOC_ORDER 内、结论必须 ∈ {useful, useless}、文字可选 ≤500 字符）后追加写 `.fenix/help_feedback.jsonl`（运行时文件，gitignored，随 admin_alerts 等运行时面惯例）。每行：`{"doc": ..., "verdict": ..., "comment": ..., "ts": ...}`，不含用户身份信息（帮助中心本身无登录态）。消费与告警面归 Non-Goal，本期只落盘。

### D4 docs lint 哨兵值双写检测

`scripts/docs_lint.py` 内置哨兵清单常量：每条哨兵 =（正则模式 + 口径描述 + 基准文件）。首版哨兵取 P1 收敛过的双写点：告警冷却期秒数、impl_run_budget、max_turns、daily_run_limit、shutdown_drain_seconds。判定：哨兵值在 docs/help/ 正文命中文件数 > 1 即告警（基准文件自身不计入「扩散」）。新增哨兵的维护口径写入知识页 docs-lint.md。机械、零语义判断、误报可控。

### D5 知识页↔代码一致性：只查存在性

知识页引用的代码锚点（`file.py` + 符号名）只校验文件在代码树存在 + 符号名可在对应文件 grep 到；不校验行号（行号漂移是常态，校验行号会产生持续误报，违背「检查器零误报才有人信」）。

### D6 锚点 slug 算法同源约定

lint 的锚点解析 slug 算法与帮助中心前端 heading id 必须一致，否则断链检查失真。约定：小写化、空白转连字符、去除 GitHub-slugger 同类标点、CJK 字符保留。lint 侧实现该函数；前端 TOC 渲染与锚点 id 生成复用同一 utils；两端一致性由「lint 对全部既有锚点零违规」这一事实回归保障（lint 先对当前全库跑零违规作为基线，前端改动时若 slug 变化会被 lint 立即捕获）。

### D7 llms.txt：入库静态产物 + --check + 覆盖断言

`docs/help/llms.txt` 作为静态产物入库（agent 与人都能直接读）；`scripts/gen_llms_txt.py` 生成 + `--check` 双模式；覆盖断言并入 `tests/test_docs_lint.py` 随 full-suite 门执行（比挂在 CI 单独步骤更贴近现有门结构）。简介取自 README 分组目录表的一句话描述，生成器解析 README 表格获得，不另维护第二份描述（避免双写）。README 自身条目及分组表未覆盖的根级文档（如 install.md 若表外）由生成器内置固定简介兜底，不因表外条目失败。

### D8 双语最小集实现位置

词条进 `core/dashboard/static/src/locales/zh-CN.ts`（唯一中文源，键 `help.*` 域）+ `en-US.ts`（enOverrides 补英文）。组标题/搜索/上一篇下一篇/反馈/目录五组界面词。en 缺键自动回落中文的既有机制（zh 为底座展开导出）保证无空白。正文内容不翻译。

### D9 体验组件的挂载位置

TOC/上下篇/反馈均在 `pages/help/index.tsx` 阅读区内实现（TOC 侧栏、导航页脚、反馈页脚）；搜索框置于帮助页头部。不新建子路由，保持 `?doc=` 单页模型。

## Risks / Trade-offs

- 全量正文拉取的内存索引在文档数量大幅增长后需后端化 → 规模阈值写进知识页，超阈值再立项。
- 哨兵清单靠人工维护 → 新口径入哨兵是文档改动任务的伴随动作（docs-lint.md 知识页写明）。
- slug 双端实现有漂移风险 → D6 的零违规基线回归兜底。
