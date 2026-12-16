<!-- knowledge: capability=project-description rev=3 sources=spec/archive/2026-09-09-add-project-description,spec/knowledge/_inbox/done/dsh-session-fenix-setup-envfile-source.md -->

# 项目简介

项目简介中英双语一句话：fenix-setup 时自动生成、以两键存于项目 config，dashboard 聚合展示时按界面语言自动切换，设置页可分别手动编辑与 AI 重新生成（一次产出双语）。

## 现行规则

- 存储位置：项目 `.fenix/config.yaml` 的 `project.description`（中文）与 `project.description_en`（英文）两键（均可选，默认空、互不联动）；`config.template.yaml` 含两字段说明。存量仅中文的项目英文键缺省——英文界面回退显示中文。
- setup 自动生成：fenix-setup 流程中由执行 agent 自身直接阅读项目根 `README.md`（缺失或信息不足时查看 package.json、pyproject.toml 等清单文件与目录结构），生成一句约 100 字的中文简介及对应的英文简介（英文为地道意译而非逐字直译、长度相当），分别写入 `project.description` / `project.description_en`；不经 claude CLI——skill 配方中的 Claude CLI 生成块（要求只输出 `{"zh","en"}` JSON）在任意 harness 会话下（含 DSH）都可省略，由执行 agent 自拟文案写入即可；不引入新的脚本依赖，也不做独立的 LLM API 客户端调用。英文缺失时只写中文键，不以默认文案冒充英文简介。
- 兜底且不阻塞：信息不足以形成简介（空仓库、无可推断文件）或写入出错时，中文写入默认文案「由 Fenix 框架管理的项目，暂无自动生成的简介。」、英文写入「A project managed by the Fenix framework; no auto-generated description yet.」；简介生成环节的任何失败 MUST NOT 阻塞 fenix-setup 后续步骤（依赖检查、目录创建、STATE.md 初始化、daemon 启动等）。
- 存量补译：`scripts/add_project_description_en.py` 为既有项目以**格式保留的行级插入**补写 `description_en`（翻译既有中文而非重新生成；plan JSON 批量、幂等跳过已有值、写前/写后双重解析校验、原子替换保留权限位），`--scan` 列出「中文有值、英文缺失」的项目。
- 聚合输出：dashboard 后端项目聚合摘要（`project_summary`，/api/projects 与 /api/overview 共用）**原样下发两键** `description` / `description_en`，后端不按请求 Accept-Language 改写——摘要索引缓存跨客户端共享，按请求改写会串语言；语言选择在展示侧做。
- 展示侧选择（dashboard 前端单源 `utils/projectDescription.ts` `pickProjectDescription`）：中文档取 `description`、英文档取 `description_en`；所选语言为空时回退另一语言（有一种就显示，不伪装「暂无简介」）；两语言皆空才展示占位文案 `overview.ledger.noDescription`。概览页台账简介行按此选择，台账关键词搜索同时匹配中英文两键；切语言经 useIntl 订阅即时生效、无需重拉。
- 设置页面板可见性：设置页作用域切换为项目级（`project:<name>`）时，左侧菜单末尾自动追加一个与该项目同名的页签（与 LLM Provider 等既有页签同级）对应简介面板；用户级作用域 MUST NOT 出现任何项目同名页签。
- 手动编辑：简介面板分「中文简介」「英文简介」两个编辑区，一次保存同时提交两键（基线/归属/判脏口径两语言同构，任一语言有未保存改动即脏）；保存写回当前项目 config 并同步刷新面板与项目列表展示。某语言空而另一语言有值时，编辑区下方提示该语言界面将回退显示对方。
- AI 重新生成：面板提供「AI 自动生成」操作，由后端接口以 harness one_shot（headless claude CLI）**一次 spawn 产出双语**——prompt 要求只输出 `{"zh": "...", "en": "..."}` JSON；解析按「原文 → 去代码块围栏 → 首尾花括号截取」三候选 → 行标签（`zh:`/`en:`）→ 整段当中文（英文留空）逐级容错，不因格式漂移把整次生成判失败；生成缺某语言时该语言保留既有值（不静默清空），回包携落盘后的生效值供面板回填并以同值二次保存（幂等）；两种语言各自 4KB 截断落盘。生成期间界面呈进行中状态；执行失败（超时、CLI 不可用等）文案经 `core/i18n.py` 目录按 Accept-Language 展开（`error.describe_*` 键族，无头回退 zh），以 HTTP 200 + `{error}` 回包并保留原值不变。

## 代码锚点

- 双语 prompt 构造与容错解析：core/dashboard/routes/project_routes.py（_build_describe_prompt / _parse_bilingual_description / _truncate_description / _api_project_describe）
- 两键读回显与写合并/校验：core/dashboard/data/config_admin.py（read_effective_config 提取 description/description_en；_deep_merge_managed 与 _write_config_locked 两键独立分支）
- 聚合摘要下发两键：core/dashboard/data/summary.py（project_summary）
- 展示侧语言选择单源：core/dashboard/static/src/utils/projectDescription.ts（pickProjectDescription / projectDescriptionSearchText）
- 消费面：core/dashboard/static/src/pages/overview/components/ProjectTable.tsx（简介行 + 双语搜索）、core/dashboard/static/src/pages/settings/components/ProjectProfilePanel.tsx（中英双编辑区）
- setup 配方：skills/fenix-setup/SKILL.md 步骤 5；模板：.fenix/config.template.yaml
- 存量补译脚本：scripts/add_project_description_en.py
- 守卫测试：tests/test_dashboard_api.py::TestProjectDescribeBilingual、tests/test_dashboard_data.py（description_en 用例）、core/dashboard/static/tests/projectDescription.test.mjs

## 溯源

- 2026-09-09 add-project-description（spec/archive/2026-09-09-add-project-description） — 新增本能力：setup 自动生成与兜底规则、config 存储与模板、聚合输出与前端展示、设置页面板（项目级作用域限定）手动编辑与 AI 重新生成
- 2026-11-27 dsh-session-fenix-setup-envfile-source（spec/knowledge/_inbox/done/dsh-session-fenix-setup-envfile-source.md） — setup 自动生成规则改写：生成主体从「执行 skill 的 Claude 会话」泛化为执行 agent 自身（任意 harness、DSH 会话同样成立），Claude CLI 生成块可省略
- 2026-12-16 project-description-bilingual — 简介改中英双语两键落盘（description / description_en）；摘要原样下发两键、展示侧按界面语言档选择并回退另一语言；设置页双编辑区与 AI 一次生成双语（JSON 输出容错解析、缺语言保留既有值）；执行失败文案目录化；存量项目补译脚本；setup 配方改双语
