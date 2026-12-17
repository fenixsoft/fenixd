# Agent 产物语言

<!-- knowledge: capability=locale-artifact-language rev=3
     sources=spec/changes/add-locale-driven-artifacts-and-titles,spec/changes/add-spec-level-locale-override,spec/changes/add-spec-metadata-defaults-and-lint -->

agent 产出的自然语言内容（文档、描述、标题、理由、报告、审查台账字段）的语言由运行时解析决定：SPEC 级 `locale` 覆盖优先于项目 locale，提示词本体单语成文、永不翻译，产物语言由框架在每条提示词末尾注入的「产物语言」段声明（ADR-405），解析粒度按实现对象归属裁定（ADR-407）。

## 规则

- **产物语言三级解析链**：单源函数 `core/i18n.py::spec_locale(project_root, spec_name)` 解析产物语言，优先级为 SPEC `.spec.yaml` 的 `locale` 字段（仅接受 `zh` / `en`）→ 项目 `general.locale` → `zh`。`.spec.yaml` 无 `locale`、字段非法、文件缺失或解析失败时回退项目 locale，不报错；`.spec.yaml` 读取委托 `core/spec_mode.py::read_spec_locale`（与 `read_spec_mode` 同居同模式，非法值回退 `None`），`spec_locale` 只负责回退链。
- **解析粒度按实现对象归属**：`spec_name` 存在且该 SPEC 是本次 run 的实现/评审/验证对象时按 SPEC 解析——覆盖 `_build_prompt` 全部车道（planner-plan / planner-judge / implementer / fast-track / verifier / spec-review / administrator / arbiter / dispute-judge）、repair、code-fix（修复轮 `spec_name` 是失败用例所属 SPEC；周期批无 SPEC 名时回退项目 locale，不抛错）。无 SPEC 对象的路径按项目 locale 解析——self-review、evolution（条目复核语义，不是实现某 SPEC）、周期 code-review；knowledge 三车道（distill / backfill / audit）恒按项目 locale，知识页是项目级产物。判定规则单源写在 `_locale_section` 的 docstring，后续车道接入按同一判据归类。
- **产物语言与界面语言解耦**：产物语言的来源是 SPEC 声明与项目配置——界面语言属于看 Dashboard 的人（宿主决定）；英文界面查看 `general.locale: zh` 且 SPEC 无覆盖的项目时，agent 产物仍是中文。
- **注入段机制**：每条 agent 提示词末尾（运行时注入段之后、项目级附加段之前）注入「产物语言」段（加粗硬规则形态、两三行短段），声明当前解析出的产物语言与「保持原样」边界；文案单源 `core/i18n.py` 消息目录键 `prompt.locale_artifact_language`（zh/en 各一条，框架内唯一双语件），渲染单点 `prompt_builder._locale_section()`；注入不改既有注入段（任务进度契约、结果文件硬门等）的相对顺序。
- **全构建路径覆盖**：`_build_prompt` 主路径之外，repair / self-review / evolution / code-review / code-fix 五条专用构建路径（各自收尾、不经统一注入点）与 knowledge 三车道（拼装方直接调 `core.i18n.t`，不经 prompt_builder）注入同一段；新增提示词构建路径必须注入产物语言段，并按实现对象归属判据声明解析粒度——漏注入不报错，产物静默回退缺省中文。
- **语言风格边界**：产物中代码标识符、路径、命令、枚举值、JSON 键、日志与报错原文一律保持原样；引用用户或 SPEC 原文时不翻译。
- **提示词不得硬编码产物语言**：`agents/*.md` 与 prompt_builder 注入段不得出现把某类产物限定为中文（或任何单一自然语言）的规则；示例占位语言中立（`<描述>`、`<一句话理由>`）；唯一例外是 SPEC 标题字段 `title` / `title_en` 的字段说明。提示词契约测试锚点语言无关（占位符、字段名、枚举、路径 token）。
- **产出侧写 `locale`（脚手架默认值，add-spec-metadata-defaults-and-lint）**：脚手架 `core/spec_gen.py::new_change` 创建 `.spec.yaml` 时即写 `locale: <项目 locale>`（`created` 行后追加；`project_locale` 局部导入防环，导入或解析失败回退 `zh`）——「项目与 SPEC 同语言」的常见情形零依赖起草 agent；fenix-new 立项以其他语言起草时改写该行（`--modify --locale <zh|en>` 可改，不改则保留）；evolution 落盘 `.spec.yaml` 时写 `locale: <当时项目 locale>`（通道不变）。SPEC 的工作语言在立项时确定，之后项目 locale 变更不回写存量 SPEC。
- **晋升 lint 校验取值、缺失告警**：`.spec.yaml` 出现 `locale` 时取值必须为 `zh` / `en`，否则违规并给出处方（独立函数 `_lint_locale`，add-spec-level-locale-override）；字段整行缺失不违规但记一条 logger warning（`_lint_title_dir` title 通过分支与 `title_en` 缺失告警并列产出，add-spec-metadata-defaults-and-lint 2.1）——不计 violations、不阻塞晋升，键出现但取值为空/非法的信号归取值门，不重复告警。读侧宽容回退与写侧 lint（告警 + 取值硬门）互补。
- **产出侧标题一次生成双语**：fenix-new 立项按项目 locale 决定主标题语言写 `title`，同时生成另一语言写 `title_en`（两行都写）；evolution 条目可选 `title_en` 落盘映射（与 `title_cn` 同款形态关卡），缺失不落行、草稿不作废；evolution 通道不做主标题语言决策（`title` 恒由条目 `title_cn` 映射），主标题语言缺口由晋升 lint 告警暴露。标题存储/读侧/展示规则见 spec-lifecycle 域 [spec-chinese-title](../spec-lifecycle/spec-chinese-title.md)。
- **API 透传 `locale`**：`/api/specs` 列表项与 `/api/specs/<spec>` 详情各含 `locale` 字段（string | null，键不缺位），取自 `.spec.yaml` `locale`，缺失或非法为 null；前端类型同步，不加徽章、筛选等展示元素。

## 代码锚点

- 解析单源与注入段文案：core/i18n.py（`spec_locale`、`project_locale`、键 `prompt.locale_artifact_language`）
- `.spec.yaml` locale 读取：core/spec_mode.py（`read_spec_locale`）
- 渲染单点与各构建路径注入：core/agent_runner/prompt_builder.py（`_locale_section`）
- knowledge 三车道拼装方注入：core/knowledge.py、core/knowledge_backfill.py、core/knowledge_audit.py
- locale 配置键：core/config.py（`general.locale` 白名单校验）
- 产出侧写 locale 与双语标题：core/spec_gen.py（`new_change` 脚手架默认行）、skills/fenix-new/SKILL.md、core/evolution.py（`_valid_title_en` / `spec_yaml_text`）
- 晋升 lint：core/pm_engine/promotion.py
- API 透传：core/dashboard/data/summary.py、core/dashboard/static/src/services/dashboard.ts
- 守卫测试：tests/test_locale_artifact_language.py（注入段存在性、各路径解析粒度与提示词扫描）、tests/test_spec_bilingual_titles.py

## 溯源

- 2026-12-16 add-locale-driven-artifacts-and-titles（spec/changes/add-locale-driven-artifacts-and-titles/） — 新建本页：产物语言注入段（全构建路径 + knowledge 三车道）、项目 locale 解析与界面语言解耦、提示词硬编码产物语言清理、fenix-new 按 locale 双语标题生成与 evolution 可选 `title_en` 落盘映射；提示词单语定调见 ADR-405
- 2026-12-17 add-spec-level-locale-override（spec/changes/add-spec-level-locale-override/）：解析链改为 SPEC `.spec.yaml` `locale` → 项目 locale → `zh` 三级优先，解析粒度按实现对象归属（有 SPEC 对象路径按 SPEC 解析；self-review / evolution / 周期 code-review 与 knowledge 三车道保持项目 locale）；产出侧（fenix-new / evolution）写 `locale`、晋升 lint 校验取值（缺失合法）；`/api/specs` 列表与详情透传 `locale`；解析粒度裁定见 ADR-407
- 2026-12-17 add-spec-metadata-defaults-and-lint（spec/changes/add-spec-metadata-defaults-and-lint/）：产出侧义务改为「脚手架默认写 `locale`，起草 agent 按需改写」——`new_change` 创建 `.spec.yaml` 即写项目 locale 行（防环导入失败回退 zh），fenix-new 以其他语言起草时改写、evolution 通道不变；晋升 lint 补 `locale` 缺失告警（title 通过分支并列产出，只留痕不拦截）
