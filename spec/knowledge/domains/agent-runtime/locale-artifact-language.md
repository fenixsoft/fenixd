# Agent 产物语言

<!-- knowledge: capability=locale-artifact-language rev=1
     sources=spec/changes/add-locale-driven-artifacts-and-titles -->

agent 产出的自然语言内容（文档、描述、标题、理由、报告、审查台账字段）跟随项目 locale 的运行时机制：提示词本体单语成文、永不翻译，产物语言由框架在每条提示词末尾注入的「产物语言」段声明（ADR-405）。

## 规则

- **产物语言 = 项目 locale**：agent 产物使用项目 `.fenix/config.yaml` `general.locale`（白名单 `zh`/`en`，缺省 `zh`；配置缺失、为空或非法回退 `zh`）对应的语言；代码标识符、路径、命令、枚举值、JSON 键、日志与报错原文一律保持原样；引用用户或 SPEC 原文时不翻译。
- **产物语言与界面语言解耦**：产物语言只由项目配置决定——界面语言属于看 Dashboard 的人（宿主决定），产物语言属于项目；英文界面查看 `general.locale: zh` 的项目时，agent 产物仍是中文。
- **注入段机制**：每条 agent 提示词末尾（运行时注入段之后、项目级附加段之前）注入「产物语言」段（加粗硬规则形态、两三行短段），声明产物语言与「保持原样」边界；文案单源 `core/i18n.py` 消息目录键 `prompt.locale_artifact_language`（zh/en 各一条）——框架内唯一双语件；渲染单点 `prompt_builder._locale_section()`。注入不改既有注入段（任务进度契约、结果文件硬门等）的相对顺序。
- **全构建路径覆盖**：`_build_prompt` 主路径之外，repair / self-review / evolution / code-review / code-fix 五条专用构建路径（各自收尾、不经统一注入点）与 knowledge 三车道（distill / backfill / audit，拼装方直接调 `core.i18n.t`，不经 prompt_builder）注入同一段；新增提示词构建路径必须注入产物语言段——漏注入不报错，产物静默回退缺省中文。
- **提示词不得硬编码产物语言**：`agents/*.md` 与 prompt_builder 注入段不得出现把某类产物限定为中文（或任何单一自然语言）的规则；示例占位语言中立（`<描述>`、`<一句话理由>`）；唯一例外是 SPEC 标题字段 `title` / `title_en` 的字段说明。提示词契约测试锚点语言无关（占位符、字段名、枚举、路径 token）。
- **产出侧标题一次生成双语**：fenix-new 立项按项目 locale 决定主标题语言写 `title`，同时生成另一语言写 `title_en`（两行都写）；evolution 条目可选 `title_en` 落盘映射（与 `title_cn` 同款形态关卡），缺失不落行、草稿不作废；evolution 通道不做主标题语言决策（`title` 恒由条目 `title_cn` 映射），主标题语言缺口由晋升 lint 告警暴露。标题存储/读侧/展示规则见 spec-lifecycle 域 [spec-chinese-title](../spec-lifecycle/spec-chinese-title.md)。

## 代码锚点

- 注入段文案单源与 locale 解析：core/i18n.py（键 `prompt.locale_artifact_language`、`project_locale`）
- 渲染单点与各构建路径注入：core/agent_runner/prompt_builder.py（`_locale_section`）
- knowledge 三车道拼装方注入：core/knowledge.py、core/knowledge_backfill.py、core/knowledge_audit.py
- locale 配置键：core/config.py（`general.locale` 白名单校验）
- evolution 落盘映射：core/evolution.py（`_valid_title_en` / `spec_yaml_text`）
- 产出侧双语标题纪律：skills/fenix-new/SKILL.md
- 守卫测试：tests/test_locale_artifact_language.py（注入段存在性与提示词扫描）、tests/test_spec_bilingual_titles.py

## 溯源

- 2026-12-16 add-locale-driven-artifacts-and-titles（spec/changes/add-locale-driven-artifacts-and-titles/） — 新建本页：产物语言注入段（全构建路径 + knowledge 三车道）、项目 locale 解析与界面语言解耦、提示词硬编码产物语言清理、fenix-new 按 locale 双语标题生成与 evolution 可选 `title_en` 落盘映射；提示词单语定调见 ADR-405
