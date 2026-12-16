## Context

- `general.locale`（`core/config.py`，缺省 `zh`，白名单 `zh`/`en`）目前只驱动 CLI 人读输出与后端展示消息；Dashboard 界面语言跟随宿主（`embedMount.ts` 的 `locale` 参数，`Accept-Language` 兜底）。两者已解耦。
- 项目简介已有双语先例：`project.description` / `project.description_en` 两键，前端单源 `utils/projectDescription.ts::pickProjectDescription(fields, locale)` 按界面语言选择并回退。本 SPEC 的标题选择沿用同一模式。
- SPEC 标题现状（见知识页 `spec-lifecycle/spec-chinese-title.md`）：`.spec.yaml` `title` 单字段；读侧单点 `core/dashboard/data/spec_docs.py::read_spec_title`（活跃优先、归档回退、mtime 缓存）；`/api/specs` 与详情透传 `title`；前端 `pages/projects/list.tsx`（两处）与 `detail.tsx`（一处）直接渲染；晋升 lint `core/pm_engine/promotion.py::_lint_title_dir` 只校验非空字符串。
- 提示词中 10 处硬编码产物语言（code-review 语言契约与示例、fast-track 场景描述示例、knowledge-distill H1、planner-judge 两处、planner-plan 字段表、prompt_builder 的 quality-gate `reason`、fenix-new 两处标题纪律）。
- 契约测试 `tests/test_agent_prompt_contract_*.py` 的锚点是占位符、字段名、枚举、路径等语言无关 token，少数锚点含"中文"字样需同步。

## Goals / Non-Goals

**Goals**

- G1：任何车道、任何项目的 agent 产物语言 = 项目 `general.locale`，提示词本身不翻译。
- G2：SPEC 标题双语存储，Dashboard 按界面语言展示，三级容错（当前语言 → 另一语言 → spec name）。
- G3：产出侧（fenix-new、evolution）一次生成两种标题，新 SPEC 不再需要回填。
- G4：存量兼容：没有 `title_en` 的 SPEC 行为与现状一致。

**Non-Goals**

- 不翻译 `agents/*.md`、知识页、SPEC 文档、`core/` 的告警与 lint 文案。
- 不改 `title` 字段名、不改 `title` 的必填性、不做 `.spec.yaml` 迁移。
- 不改 Dashboard 界面语言的决定方式（仍跟随宿主）。
- 不回填存量 SPEC 的英文标题（由 `add-english-titles-for-active-specs` 承担）。
- 不强制 `title_en` 必填（容错优先，lint 只告警）。

## Decisions

- **D1 提示词不翻译，注入段是唯一双语件。** 注入段文案放 `core/i18n.py` 消息目录（`prompt.locale_artifact_language`，zh/en），由 `prompt_builder` 新增 `_locale_section()` 渲染，追加在每条提示词的注入段末尾、项目级附加段之前。五条专用构建路径（repair / self-review / evolution / code-review / code-fix——均不走 `_build_prompt` 统一注入点，各自以 `prompt += _project_extra_section(...)` 收尾）与 knowledge 三条车道的拼装方各自追加同一段（knowledge 侧直接调 `core.i18n.t`，避免反向依赖 prompt_builder）。`general.locale` 读取复用 `ConfigLoader` 现有解析（缺省 `zh`，非法值由加载期校验兜底）。
- **D2 产物语言取项目 locale，不取界面语言。** 界面语言属于看 Dashboard 的人，产物语言属于项目；英文用户看英文界面但项目是中文 SPEC 时，产物应仍是中文。两者解耦，文档明确。
- **D3 字段：保留 `title`，新增 `title_en`。** `title` 的语义改为"项目 locale 语言的展示标题"，字段名不动以避免迁移与 lint 改动；`title_en` 可选。读侧新增 `read_spec_titles(project_root, spec_name, archive_dirs)` 返回 `{"title": str|None, "title_en": str|None}`，与 `read_spec_title` 共用同一缓存键与解析路径（同一份 yaml 只读一次），`read_spec_title` 保留为薄包装供既有调用方使用。
- **D4 前端回退链与项目简介同模式。** 新增 `utils/specTitle.ts::pickSpecTitle(fields, name, locale)`：英文界面取 `title_en || title || name`，中文界面取 `title || title_en || name`；两者都空时返回 `name`，调用方据此决定是否渲染副标题行（现状是 title 为空就不渲染，新逻辑是两种标题都空才不渲染；spec name 已在主行显示，副标题不再重复 name）。用户原话是"都缺失就使用 spec name"，此处把"name"理解为不渲染副标题行、主行即 name，视觉结果等价且不重复。搜索文本拼接两种标题（`specTitleSearchText`），与 `projectDescriptionSearchText` 同模式。
- **D5 lint 策略。** `_lint_title_dir` 保持 `title` 必填；新增 `title_en` 缺失告警（logger warning，不计入 violations），`_TITLE_PRESCRIPTION` 文案改为语言中立。SPEC-B 回填完成后告警自然消失。
- **D6 产出侧双通道。** fenix-new §2/§3.1.4：按项目 locale 决定主标题语言，同时给出另一语言标题；两者都写入 `.spec.yaml`（`title` 与 `title_en`），长度纪律（5-25 字 / 5-80 字符）只约束生成侧。evolution 条目 schema 新增可选 `title_en`（kebab 名之外的英文展示名），`core/evolution.py` 落盘时映射到 `.spec.yaml` `title_en`，缺失不落该行、草稿不作废（与 `title_cn` 容错同款）。evolution 通道不做主标题语言决策：`title` 仍由条目 `title_cn` 映射（中文），英文项目经 evolution 立项的 SPEC 以可选 `title_en` 供前端按界面语言显示，主标题语言对齐靠 lint 告警提示补齐。
- **D7 注入段措辞用硬规则形态。** 段首加粗 `**必须**`，列明"产物（文档、描述、标题、理由、报告）用 {locale}语言；代码标识符、路径、命令、枚举值、JSON 键、日志原文一律保持原样；引用用户/SPEC 原文时不翻译"。位置在末尾是为了与现有注入段一致，不改变既有段落顺序。

## Risks / Trade-offs

- **注入段在末尾可能被弱关注**：用加粗硬规则 + 两三行短段，并在契约测试里锁定其在构建产物中的存在；对比实验由 SPEC-B 之后的实际 run 观察。
- **中文提示词驱动英文产物时，示例中的中文占位可能被照抄**：所有示例占位改为语言中立（`<描述>`），产物语言只由注入段决定。
- **两种标题都不存在的存量 SPEC**：行为与现状一致（不渲染副标题行）。
- **搜索匹配范围扩大**：名称搜索拼接两种标题后，英文界面也能用中文标题命中，属预期增强。
- **`title` 语义改名不改字段**：文档与知识页必须明确"title = 项目 locale 语言的标题"，否则英文项目的新 SPEC 会把英文写进 `title`、中文写进 `title_en`——这是允许的（回退链保证显示正确），但 fenix-new 必须按 locale 决定主标题语言，避免同一项目内不一致。
- **evolution 通道的 `title` 语言边界**：evolution 落盘 `title` 恒来自条目 `title_cn`（中文），英文项目经 evolution 立项若条目只带 `title_en`，SPEC 无 `title` 行——晋升 lint 照常按 `title` 必填违规提示补齐，不在本 SPEC 放宽（`add-english-titles-for-active-specs` 回填存量，新增缺口由 lint 告警暴露）。
