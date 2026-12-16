## Deliverables

```yaml
- path: core/i18n.py
  kind: modify
- path: core/agent_runner/prompt_builder.py
  kind: modify
- path: core/knowledge.py
  kind: modify
- path: core/knowledge_backfill.py
  kind: modify
- path: core/knowledge_audit.py
  kind: modify
- path: agents/code-review.md
  kind: modify
- path: agents/fast-track.md
  kind: modify
- path: agents/planner-plan.md
  kind: modify
- path: agents/planner-judge.md
  kind: modify
- path: agents/knowledge-distill.md
  kind: modify
- path: agents/evolution.md
  kind: modify
- path: core/dashboard/data/spec_docs.py
  kind: modify
- path: core/dashboard/data/summary.py
  kind: modify
- path: core/dashboard/data/__init__.py
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: core/dashboard/static/src/utils/specTitle.ts
  kind: new
- path: core/dashboard/static/src/utils/specTitle.test.ts
  kind: new
- path: core/dashboard/static/src/pages/projects/list.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/detail.tsx
  kind: modify
- path: core/pm_engine/promotion.py
  kind: modify
- path: core/evolution.py
  kind: modify
- path: skills/fenix-new/SKILL.md
  kind: modify
- path: tests/test_locale_artifact_language.py
  kind: new
- path: tests/test_spec_bilingual_titles.py
  kind: new
- path: tests/test_agent_prompt_contract_code_review.py
  kind: modify
- path: tests/test_agent_prompt_contract_fast_track.py
  kind: modify
- path: tests/test_agent_prompt_contract_planner_judge.py
  kind: modify
- path: tests/test_agent_prompt_contract_knowledge_distill.py
  kind: modify
- path: tests/test_title_promotion_gate.py
  kind: modify
- path: docs/help/reference/09-config.md
  kind: modify
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md
  kind: modify
```

## 1. 注入段与 locale 解析

- [x] 1.1 `core/i18n.py` 新增消息键 `prompt.locale_artifact_language`，zh 与 en 各一条文案：产物（文档、描述、标题、理由、报告、台账字段）**必须**用 {locale} 语言书写；代码标识符、路径、命令、枚举值、JSON 键、日志与报错原文一律保持原样；引用用户或 SPEC 原文时不翻译。段标题「产物语言」。
- [x] 1.2 `core/agent_runner/prompt_builder.py` 新增 `_locale_section()`：经 ConfigLoader 读取 `general.locale`（缺省 `zh`，空或非法回退 `zh`），渲染上述键；在 `_build_prompt` 的运行时注入段之后、`_project_extra_section` 之前追加；repair / self-review / evolution / code-review / code-fix 五条专用构建路径同样追加（各自 `prompt += _project_extra_section(...)` 之前）。
- [x] 1.3 `core/knowledge.py`（distill 与 inbox 折叠提示词拼装）、`core/knowledge_backfill.py`（`build_prompt`、`build_prehistoric_prompt`）、`core/knowledge_audit.py`（`build_audit_prompt`）末尾追加同一段，直接调用 `core.i18n.t`，不反向依赖 prompt_builder。
- [x] 1.4 新增 `tests/test_locale_artifact_language.py`：对 `general.locale` 为 `zh` / `en` / 缺省三种配置，分别断言 `_build_prompt` 全车道、五条专用路径、三条 knowledge 路径构建出的提示词都含「产物语言」段且语言正确；断言既有注入段（任务进度契约、结果文件硬门等）相对顺序不变。

## 2. 提示词硬编码清理

- [x] 2.1 `agents/code-review.md`：输出契约示例里 `title` / `description` / `suggestion` 的"中文"字样改为语言中立占位；「title 与语言」节改为"三个字段与项目 locale 语言一致，代码标识符、路径、API 名等专有名词保持原样，需要引用英文原话放 `evidence`"。
- [x] 2.2 `agents/fast-track.md`、`agents/planner-plan.md`、`agents/planner-judge.md`：场景与 Bug 的 `description` 示例改为 `<描述>` 类中立占位；`agents/knowledge-distill.md` 能力页 H1 占位改为 `# <能力名（项目 locale 语言）>`。
- [x] 2.3 `core/agent_runner/prompt_builder.py` 质量门禁段的 `"reason": "<非空中文说明>"` 改为 `"reason": "<非空说明，项目 locale 语言>"`。
- [x] 2.4 同步 `tests/test_agent_prompt_contract_code_review.py`、`tests/test_agent_prompt_contract_fast_track.py`、`tests/test_agent_prompt_contract_planner_judge.py`、`tests/test_agent_prompt_contract_knowledge_distill.py` 中含"中文"的锚点（改为语言中立 token）；在 `tests/test_locale_artifact_language.py` 增加扫描断言：`agents/*.md` 与 prompt_builder 注入段文案中不得出现"必须用中文""中文描述""非空中文说明"等限定产物语言的表述（`title`/`title_en` 字段说明除外）。

## 3. 标题存储、读侧与 API

- [x] 3.1 `core/dashboard/data/spec_docs.py` 新增 `read_spec_titles(project_root, spec_name, archive_dirs=None)`：与 `read_spec_title` 同一缓存键、同一次 yaml 解析，返回 `{"title": str|None, "title_en": str|None}`；`read_spec_title` 改为调用它的薄包装，签名与返回语义不变。
- [x] 3.2 `core/dashboard/data/summary.py` 的 SPEC 列表项与详情视图新增 `title_en` 字段（string | null，键不缺位）；`core/dashboard/data/__init__.py` 门面导出 `read_spec_titles`。
- [x] 3.3 `core/dashboard/static/src/services/dashboard.ts` 的 SPEC 列表项与详情类型新增 `title_en?: string | null`。
- [x] 3.4 新增 `tests/test_spec_bilingual_titles.py`：双字段读取、仅 `title` 时 `title_en` 为 null、归档回退读取、`/api/specs` 与详情接口键不缺位。

## 4. 前端展示与容错

- [x] 4.1 新增 `core/dashboard/static/src/utils/specTitle.ts`：`pickSpecTitle(fields, name, locale)`（英文界面取 `title_en || title`，中文界面取 `title || title_en`，两者皆空返回空串）、`specTitleSearchText(fields)` 拼接两种标题；`isEnglishLocale` 复用 `utils/projectDescription.ts` 的实现。
- [x] 4.2 `pages/projects/list.tsx` 桌面表格与移动卡片两处、`pages/projects/detail.tsx` 一处改用 `pickSpecTitle`，返回空串时不渲染副标题行（主行已显示 spec name）。
- [x] 4.3 列表页名称搜索的匹配文本改为 `spec + specTitleSearchText`，使另一语言标题也能命中。
- [x] 4.4 新增 `core/dashboard/static/src/utils/specTitle.test.ts`：英文界面取英标题、英文缺失回退中文、中文界面取中标题、双缺失返回空串、搜索文本含两种标题。

## 5. 产出侧与 lint

- [x] 5.1 `skills/fenix-new/SKILL.md` §2 与 §3.1.4：按项目 `general.locale` 决定 `title` 的语言，同时生成另一语言标题写入 `title_en`；长度纪律分语言（中文 5-25 字、英文 5-80 字符），两者均为 YAML plain scalar 安全形态；给出写入两行的脚本示例。同文件其余含「中文标题」限定字样处（§4 lint 预检五项描述、提交前补写纪律）同步语言中立化，与 5.4 的 lint 处方文案改写联动。
- [x] 5.2 `core/evolution.py`：条目 schema 新增可选 `title_en`，落盘时映射到 `.spec.yaml` `title_en` 行，缺失不落该行、草稿不作废；`agents/evolution.md` 条目契约段同步说明 `title_en`（可选，英文展示名，与 `title_cn` 同纪律），顺带校正该文件中 `title_cn` 缺失「落盘校验会判该草稿作废」的过时表述（实际机制为省略 `title` 行、草稿不作废，见 `core/evolution.py` 草稿契约 docstring 与知识页 `spec-chinese-title`）。
- [x] 5.3 `core/pm_engine/promotion.py`：`_lint_title_dir` 在 `title_en` 缺失时记一条 warning（不计入 violations、不阻塞晋升）；`_TITLE_PRESCRIPTION` 文案改为语言中立并指引同时补齐两种标题。
- [x] 5.4 `tests/test_title_promotion_gate.py` 中锁定 `title: <5-25字中文标题>` 与「中文标题存在性 lint 未通过」处方文案的断言改为新文案；`tests/test_spec_bilingual_titles.py` 补充：evolution 条目三种形态（只有 `title_cn` / 只有 `title_en` / 两者）的落盘结果；lint 在仅 `title` 时通过且有告警、双字段时通过且无告警。

## 6. 文档与知识页

- [x] 6.1 `docs/help/reference/09-config.md`：新增 `general.locale` 配置条目（该文件现无此条目，`locale` 字样仅见于 Dashboard 界面语言偏好描述），写明白名单与缺省，并补充"产物语言"语义（agent 产物随项目 locale；与 Dashboard 界面语言解耦，界面语言跟随宿主），说明 `title` / `title_en` 的写入规则。
- [x] 6.2 `docs/help/guides/08-dashboard.md`：SPEC 列表与详情的标题按界面语言选择、三级容错、名称搜索同时匹配两种标题。
- [x] 6.3 `spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md`：更新规则段（双字段存储、`read_spec_titles` 读侧、API 透传 `title_en`、前端 `pickSpecTitle` 回退链、lint 告警策略、产出侧双语生成），`rev` 加 1，溯源段追加一行引用本 SPEC。
