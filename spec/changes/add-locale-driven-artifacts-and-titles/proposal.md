## Why

Fenix Harness 已经支持中英文：`general.locale`（缺省 `zh`）驱动 CLI 与后端展示消息，Dashboard 跟随宿主界面语言。但 agent 的**产物语言**仍被提示词硬编码为中文，共 10 处（审查台账 `title`/`description`/`suggestion`、场景与 Bug 的 `description`、知识页 H1、quality-gate `reason`、fenix-new 的标题生成纪律）。英文用户写英文 SPEC，拿到的审查台账、场景集、知识页却全是中文。

SPEC 标题同样只有中文字段：`.spec.yaml` 的 `title` 是中文展示名，英文界面下列表页与详情页仍显示中文标题。

对主流 agent 框架的调研结论一致（Cline、Roo Code、Qwen Code、OpenHands、MetaGPT）：**提示词保持单一语言，不翻译；产物语言由运行时设置注入提示词**。提示词是给模型读的，模型对中文指令遵循良好；翻译提示词只会引入规则漂移风险（本仓库近期的提示词重写中修正了 20 余处"同一规则两处措辞不同"的矛盾），对模型没有收益。

## What Changes

- **新增注入段「产物语言」**：所有 agent 提示词末尾由框架注入一段两三行的语言指令，声明产物语言等于项目 locale（`.fenix/config.yaml` 的 `general.locale`，缺省 `zh`），代码标识符、路径、命令、枚举值、JSON 键一律保持原样。这是框架里唯一的双语文案（zh/en 各一条，放在 `core/i18n.py` 消息目录）。覆盖 `core/agent_runner/prompt_builder.py` 的全部构建路径（`_build_prompt` 及 repair / self-review / evolution / code-review / code-fix 五条专用路径——后者均不走 `_build_prompt` 统一注入点）与 knowledge 三条车道的提示词构建器。
- **提示词硬编码清理**：`agents/*.md` 中 10 处"必须用中文"改为"与项目 locale 一致"，产物示例里的"中文描述"改为语言中立的占位。
- **SPEC 双语标题**：`.spec.yaml` 新增可选字段 `title_en`（英文标题）；既有 `title` 字段名不变，语义改为"项目 locale 语言的展示标题"。读侧 `read_spec_title` 同源读出 `title_en`，`/api/specs` 列表项与 `/api/specs/<spec>` 详情透传两字段。
- **Dashboard 按界面语言选标题**：列表页两处与详情页一处按当前界面 locale 选择标题，容错链为"当前语言标题 → 另一语言标题 → spec name"，三者都没有时不渲染副标题行（沿用现状）。名称搜索同时匹配两种标题。
- **产出侧同步**：`skills/fenix-new/SKILL.md` 立项时生成两种标题（项目 locale 为 `zh` 时中文为主标题并给英文；为 `en` 时反过来）；evolution 条目可选 `title_en` 映射到 `.spec.yaml`，缺失不影响草稿（`title` 仍由条目 `title_cn` 映射，本 SPEC 不在 evolution 通道做主标题语言决策，见 design D6）。
- **晋升 lint**：`title` 仍必填；`title_en` 缺失只记告警不拦截（存量 52 个活跃 SPEC 由 `add-english-titles-for-active-specs` 回填）。
- 契约测试与单元测试同步：提示词契约测试锚点改为语言无关 token；新增注入段、读侧、前端选择函数的测试。

## Capabilities

### New Capabilities
- `locale-artifact-language`: agent 产物语言跟随项目 locale。注入段的内容与位置、locale 解析与回退、提示词不得硬编码产物语言、knowledge 车道覆盖、产出侧 fenix-new 按 locale 生成双语标题、evolution 新增可选 `title_en` 落盘映射。

### Modified Capabilities
- `spec-chinese-title`: SPEC 展示标题从单一中文字段改为双语（`title` / `title_en`）。存储、读侧、API 透传、Dashboard 按界面语言选择与回退、搜索匹配、晋升 lint 策略。

## Impact

- 提示词构建：`core/agent_runner/prompt_builder.py`、`core/knowledge.py`、`core/knowledge_backfill.py`、`core/knowledge_audit.py`（knowledge-distill 提示词经 `core/knowledge.py::load_distill_prompt` 读取，注入点在其拼装方）。
- 消息目录：`core/i18n.py` 新增 `prompt.locale_artifact_language` 键（zh/en）。
- 提示词：`agents/code-review.md`、`agents/fast-track.md`、`agents/knowledge-distill.md`、`agents/planner-judge.md`、`agents/planner-plan.md`、`agents/evolution.md`。
- 标题读侧与 API：`core/dashboard/data/spec_docs.py`、`core/dashboard/data/summary.py`、`core/dashboard/data/__init__.py`。
- 前端：`core/dashboard/static/src/utils/specTitle.ts` 与 `utils/specTitle.test.ts`（新）、`pages/projects/list.tsx`、`pages/projects/detail.tsx`、`services/dashboard.ts`。
- 晋升与产出侧：`core/pm_engine/promotion.py`、`core/evolution.py`、`skills/fenix-new/SKILL.md`。
- 测试：`tests/test_locale_artifact_language.py`（新）、`tests/test_spec_bilingual_titles.py`（新）、各 `tests/test_agent_prompt_contract_*.py` 锚点。
- 不改状态机、调度、`.spec.yaml` 既有字段语义、`title` 的必填性。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/08-dashboard.md
  - docs/help/reference/09-config.md
knowledge_pages:
  - spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md
no_impact: null
```
