## Why

SPEC-A（`add-locale-driven-artifacts-and-titles`）把 agent 产物语言绑定在**项目级** `general.locale`（design D2），与界面语言解耦。落地后暴露出一个盲点：产物语言只能按项目统一，无法按 SPEC 区分。

SPEC-B（`add-english-titles-for-active-specs`）本身是英文起草的，但本项目 `general.locale` 缺省为 `zh`，于是它的 spec-review 摘要、实现 summary、`quality-gates.json` 的 `reason` 全部是中文。英文界面下「质量」面板的标签是英文的（面板已 i18n），旁边 agent 写的理由却是中文，用户看到的就是这种割裂。

agent 是后台异步运行的，没有"当前看的人用什么语言"这个信息，所以不能用界面语言；正确的粒度是 **SPEC 自己的工作语言**：一份英文 SPEC 的产物就应当是英文。

## What Changes

- `.spec.yaml` 新增可选字段 `locale: zh | en`，表示该 SPEC 的工作语言。产物语言解析优先级改为：**SPEC `locale` → 项目 `general.locale` → `zh`**。存量 SPEC 没有该字段，行为与现状一致。
- `core/agent_runner/prompt_builder.py` 的 `_locale_section()` 改为按 SPEC 解析：有 SPEC 语境的构建路径（`_build_prompt`、repair、code-fix）用 SPEC locale；无 SPEC 语境的路径（self-review、evolution、周期 code-review）与 knowledge 三条车道保持项目 locale。
- 产出侧：`skills/fenix-new` 立项时写入 `locale`（缺省等于项目 locale；用户用其他语言起草时写对应值，`--modify --locale` 可改）；evolution 落盘写项目 locale。
- 晋升 lint：`locale` 出现时取值必须是 `zh` 或 `en`，否则违规；缺失不违规。
- `/api/specs` 列表项与详情透传 `locale`（string | null），前端类型同步，不加 UI。
- SPEC-B 的 `.spec.yaml` 设 `locale: en`，之后任何重跑（复评、修复、验证）产物为英文。已产出的中文记录是历史事实，不改。

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `locale-artifact-language`: 「项目 locale 解析」改为「产物语言解析」，增加 SPEC 级覆盖与解析优先级；「产出侧一次生成双语标题」的产出侧义务扩展为同时写 `locale`。

## Impact

- 解析链：`core/i18n.py`（新增 `spec_locale`，`project_locale` 保留）、`core/spec_mode.py`（新增 `read_spec_locale`，与 `read_spec_mode` 同居同模式）、`core/agent_runner/prompt_builder.py`（`_locale_section` 加 `spec_name` 参数）。
- 产出侧：`skills/fenix-new/SKILL.md`、`core/evolution.py`。
- 校验与 API：`core/pm_engine/promotion.py`、`core/dashboard/data/summary.py`、`core/dashboard/static/src/services/dashboard.ts`。
- 数据：`spec/changes/add-english-titles-for-active-specs/.spec.yaml` 加一行 `locale: en`。
- 不改界面语言的决定方式，不改 SPEC-A 的注入段文案，不改 knowledge 车道的解析粒度（知识页是项目产物，按项目语言）。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/08-dashboard.md
  - docs/help/reference/09-config.md
knowledge_pages:
  - spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md
no_impact: null
```
