# SPEC 中文标题（display name）

<!-- knowledge: capability=spec-chinese-title rev=4
     sources=spec/archive/2026-11-16-add-spec-chinese-title,spec/changes/add-locale-driven-artifacts-and-titles,spec/changes/add-english-titles-for-active-specs,spec/changes/add-spec-level-locale-override -->

SPEC 的人类可读展示名：立项双通道生成双语标题存入 `.spec.yaml`（`title` = 项目
locale 语言的展示标题 + `title_en` = 英文标题），与 kebab-case 英文名构成
name/id 关系，供列表页名称副标题展示与名称搜索命中。

## 规则

- **id/name 语义分离**：SPEC 英文名（kebab-case 目录名）= id，一切输入、寻址、排序、信号文件、STATE 条目、CLI/API 写入路径、fix-* 树构造与列排序以英文名为唯一键；标题 = name，纯展示，不进入任何寻址路径或匹配键。标题参与匹配的唯一例外：列表名称关键字过滤对两种标题做包含命中。
- **双字段存储（add-locale-driven-artifacts-and-titles）**：`.spec.yaml` 以 `title`（项目 locale 语言的展示标题，字段名与既有读侧/lint 兼容）+ `title_en`（英文标题，可选）两字段存储；存量单字段（只有 `title`）是合法形态，零迁移。长度纪律（中文 5-25 字、英文 5-80 字符）只约束生成侧，读侧与 API 不做长度校验，容错透传。
- **立项点双通道生成**：/fenix-new 通道按项目 `general.locale` 决定 `title` 的语言并同时生成另一语言标题写 `title_en`（一次写两行，§2/§3.1.4 生成纪律）；自进化通道草稿契约带可选 `title_cn` 映射 `title` 行、可选 `title_en` 映射 `title_en` 行——两行各自独立校验（`core/evolution.py::_valid_title_value` 共用关卡），缺失或非法仅省略对应行、草稿不作废。evolution 通道不做主标题语言决策（`title` 恒由条目 `title_cn` 中文映射），英文项目经 evolution 立项的主标题语言靠 lint 告警提示补齐。
- **code-fix 通道不产生标题**：`core/code_review.py::generate_fix_spec` 为纯程序化模板生成（无 LLM 起草环节），不生成标题——此类 SPEC 无 title 属合法形态，走读侧容缺（`fix-cr-` 前缀豁免晋升 title 硬门）。
- **evo 容错缺省**：草稿 spec 契约缺 `title_cn`/`title_en` 或形态非法时，落盘不含对应行、草稿不作废——与读侧缺省语义对齐。
- **`--modify` 更新语义**：经 /fenix-new `--modify` 更新既有 SPEC 时，标题可随需求演变同步更新；标题仍准确时保持不变，不强制改写。
- **存储单源 `.spec.yaml`**：与 `mode` 字段同位同模式（git 交付物、随 change 目录入库与归档迁移，无 STATE.md 运行时写放大）；YAML 书写用 plain scalar，起草纪律禁半角冒号、引号开头等易碎形态（落盘侧 `_valid_title_value` 机械关卡兜底，不再依赖生成纪律）。
- **读侧单点 `read_spec_titles`**：落 `core/dashboard/data/spec_docs.py`，同一次 yaml 解析返回 `{"title", "title_en"}`（活跃优先、归档回退、签名缓存 `(path, mtime_ns, size)` 与缓存键共用）；`read_spec_title` 保留为薄包装（返回 title 字段）供既有调用方。语义对齐 `read_spec_mode`：字段缺失 / 文件缺失 / YAML 解析失败 / 非法 spec 名一律返回 None 值不抛异常。
- **活跃优先、归档回退**：活跃 SPEC 直读 `spec/changes/<spec>/.spec.yaml`；已迁出 SPEC 经归档目录解析回退读归档目录的 `.spec.yaml`（目录名 = 日期前缀 + spec 名 + 可选冲突后缀，同层多命中取 exact 优先）。
- **归档读取不做 per-spec glob**：归档条目的标题由调用方每轮单次扫描 `spec/archive/` 建立名称→目录映射后下发（SummaryIndex 重建时建立，剥日期前缀）；活跃条目 stat + 签名缓存直读。低频非索引路径（详情页等）直接复用 `resolve_spec_dir`，不加映射参数（/api/specs 性能治理纪律）。
- **API 透传形状**：`/api/specs` 列表项与 `/api/specs/<spec>` 详情各含 `title` 与 `title_en` 两字段（string | null，缺失为 null 且键不缺位）；增量 patch 随 summary 重建自动携带，无独立通道。
- **前端按界面语言选择（pickSpecTitle 回退链）**：`utils/specTitle.ts::pickSpecTitle(fields, name, locale)` 单源——英文界面取 `title_en || title`、中文界面取 `title || title_en`（当前语言缺失回退另一语言），两者都空返回空串、调用方不渲染副标题行（主行已显示 spec name，副标题不重复 name）。列表页两处（桌面表格副标题 + 移动卡片次行）与详情页一处（richTitle 下方行）统一消费。名称搜索匹配文本 = spec + `specTitleSearchText`（两种标题拼接小写），另一语言标题同样命中——与项目简介双语选择（双语下发 + 消费侧选档）同模式，后端不按 Accept-Language 改写。
- **晋升 lint 策略**：`title` 必填不变（缺失即违规，`_TITLE_PRESCRIPTION` 处方文案语言中立并指引同时补齐两种标题）；`title_en` 缺失只记一条 logger warning、不计入 violations、不阻塞晋升（`core/pm_engine/promotion.py::_lint_title_dir`）。存量标题缺口由 `add-english-titles-for-active-specs` 回填。
- **活跃集双语齐备**：每个活跃 change（`spec/changes/` 下含 `.spec.yaml` 的目录；仅有 prototype/request 无 `.spec.yaml` 的目录不属于活跃集）同时携带非空 `title` 与非空 `title_en`；归档 SPEC 不在补写范围、永不改写（展示侧对缺失 `title_en` 回落 `title`）。英文标题从各 SPEC proposal/design 起草，描述「做什么」、不逐词直译 kebab 名（5-80 字符 plain scalar）。
- **回填审计工具单点 `scripts/backfill_spec_title_en.py`**：`list` 枚举缺 `title_en` 的活跃 change（散兵盘点）；`set <name> <title>` 行级补写——紧随 `title:` 行插入、无 `title:` 行则文件尾追加，文件其余字节原样保留（`mode`/`created`/注释/键序不动）；`verify` 仅当活跃集 `title`+`title_en` 全齐备时退出 0。`verify` 是齐备性的审计入口，不进 pytest（活跃集完整性是工作流信号不是回归，pytest 只覆盖脚本对夹具的行为）。
- **`set` 安全守卫**：标题值必须能被 `yaml.safe_load` 读回同一字符串（含 `: `、引号开头等易碎形态拒绝，退出非零且文件不动）；未知 change 名拒绝（退出非零，不建不改文件）；同参重跑幂等，恒一条 `title_en` 行、值为最新。
- **SPEC 级产物语言字段 `locale`（add-spec-level-locale-override）**：`.spec.yaml` 可选字段（值域 `zh`/`en`），决定该 SPEC 的 agent 产物语言，解析单源 `core/i18n.py::spec_locale(project_root, spec_name)`，优先级链 SPEC `locale` → 项目 `general.locale` → `zh`；`.spec.yaml` 读取委托 `core/spec_mode.py::read_spec_locale`（与 `read_spec_mode` 同居同模式：同一 yaml 解析容错口径、同一签名缓存模式，缺失/非法/文件缺失/解析失败返回 `None`，归档条目同 mode 落 `None`）。**哪些车道按 SPEC 解析**（design D2 判定规则，规则写进 `prompt_builder._locale_section` docstring 防各自解释）：`spec_name` 存在且该 SPEC 是本次 run 的实现/评审/验证对象时按 SPEC 解析——`_build_prompt` 全部模板车道（planner-plan/planner-judge/implementer/fast-track/verifier/spec-review/administrator/arbiter/dispute-judge）、`_build_repair_prompt`、`_build_code_fix_prompt`（fastlane 修复轮槽位为 SPEC 名；周期批 run_id 非 SPEC 名自动回退项目 locale）；无 SPEC 对象的路径保持项目 locale——`_build_self_review_prompt`（token 语境）、`_build_evolution_prompt`（spec_name 语义是「被复核的条目」）、`_build_code_review_prompt`（周期审查）与 knowledge 三条车道（知识页是项目级产物）继续直调 `project_locale`。**产出侧缺省写入**：fenix-new 立项写项目 locale（用户以其他语言起草时写对应值，`--modify --locale <zh|en>` 可改）、evolution 落盘写项目 locale（`spec_yaml_text` 与 title/title_en 同一写入点）——新 SPEC 默认携带该字段，缺失合法零迁移（读侧回退项目 locale）；写侧晋升 lint 硬门（`promotion.lint_locale_dir`）只校验取值：出现时必须为 `zh`/`en`（白名单单源 `core.spec_mode.VALID_SPEC_LOCALES`），白名单外违规并附处方，缺失不违规；`/api/specs` 列表与详情透传 `locale`（string | null，键不缺位），前端类型同步、不加展示元素（design D5）。

## 溯源

- 2026-11-06 add-spec-chinese-title（spec/archive/2026-11-16-add-spec-chinese-title/） — 新建本页：立项双通道（fenix-new + evo title_cn）生成 5-25 字中文标题、`.spec.yaml` title 单源存储、read_spec_title 读侧单点（活跃优先归档回退 + 签名缓存 + SummaryIndex 归档映射不做 per-spec glob）、/api/specs 与详情透传、存量全量幂等回填；id/name 语义分离定调见 ADR-330
- 2026-12-16 add-locale-driven-artifacts-and-titles（spec/changes/add-locale-driven-artifacts-and-titles/） — 双语标题改版：`title` 语义改为「项目 locale 语言展示标题」+ 新增可选 `title_en`；读侧 read_spec_titles 双字段单点（read_spec_title 改薄包装）；API 两字段透传键不缺位；前端 pickSpecTitle 回退链（utils/specTitle.ts）与搜索两种标题命中；晋升 lint title_en 缺失降级告警不拦截；产出侧 fenix-new 按 locale 一次写两行、evo 条目可选 title_en 落盘映射（`_valid_title_value` 共用关卡）
- 2026-12-16 add-english-titles-for-active-specs（spec/changes/add-english-titles-for-active-specs/） — 活跃集 title_en 存量回填：51 个活跃 `.spec.yaml` 各增一行英文标题；交付可重复脚本 scripts/backfill_spec_title_en.py（list/set/verify，行级插入字节保全 + safe_load 读回关卡）；归档集不在回填范围（Dashboard 已回落 title）
- 2026-12-17 add-spec-level-locale-override（spec/changes/add-spec-level-locale-override/） — `.spec.yaml` 新增可选 `locale` 字段（SPEC 级产物语言）：解析单源 spec_locale（read_spec_locale 同居 spec_mode）、优先级链 SPEC → 项目 → zh、D2 车道判定（实现/评审/验证对象按 SPEC，self-review/evolution/周期 code-review/knowledge 保持项目）、产出侧 fenix-new/evolution 缺省写入、晋升 lint 取值硬门、/api/specs 透传不加 UI
