## Deliverables

```yaml
- path: core/i18n.py
  kind: modify
- path: core/spec_mode.py
  kind: modify
- path: core/agent_runner/prompt_builder.py
  kind: modify
- path: core/evolution.py
  kind: modify
- path: core/pm_engine/promotion.py
  kind: modify
- path: core/dashboard/data/summary.py
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: skills/fenix-new/SKILL.md
  kind: modify
- path: spec/changes/add-english-titles-for-active-specs/.spec.yaml
  kind: modify
- path: tests/test_locale_artifact_language.py
  kind: modify
- path: tests/test_spec_level_locale.py
  kind: new
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: docs/help/reference/09-config.md
  kind: modify
- path: spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md
  kind: modify
```

## 1. 解析链

- [ ] 1.1 `core/spec_mode.py` 新增 `read_spec_locale(project_root, spec_name)`：与 `read_spec_mode` 同居同模式（`yaml.safe_load`，活跃优先、归档回退与 `read_spec_mode` 一致），返回 `zh` / `en` 或 `None`（缺失、非法、文件缺失、解析失败一律 `None`，不抛错）。
- [ ] 1.2 `core/i18n.py` 新增 `spec_locale(project_root, spec_name)`：`spec_name` 为空直接返回 `project_locale(project_root)`；否则 `read_spec_locale` 有值即返回，`None` 回退 `project_locale`。`project_locale` 保留不动。
- [ ] 1.3 `core/agent_runner/prompt_builder.py` 的 `_locale_section` 增加 `spec_name: str | None = None` 参数并改调 `spec_locale`；docstring 写明 design D2 的判定规则（SPEC 是本次 run 的实现/评审/验证对象时按 SPEC 解析）。`_build_prompt`、`_build_repair_prompt`、`_build_code_fix_prompt` 传入 `spec_name`（可能为空）；`_build_self_review_prompt`、`_build_evolution_prompt`、`_build_code_review_prompt` 不传。knowledge 三条车道的调用点不改。

## 2. 校验与 API

- [ ] 2.1 `core/pm_engine/promotion.py`：`.spec.yaml` 的 `locale` 出现且取值不在 `zh` / `en` 时记一条违规并给出处方（改为 `zh` 或 `en`，或删除该行）；缺失不违规。
- [ ] 2.2 `core/dashboard/data/summary.py` 的 SPEC 列表项与详情视图新增 `locale` 字段（取 `read_spec_locale`，`None` 透传为 null，键不缺位）；`core/dashboard/static/src/services/dashboard.ts` 对应类型新增 `locale?: string | null`，不加展示元素。

## 3. 产出侧

- [ ] 3.1 `skills/fenix-new/SKILL.md`：§3.1 新增「写入产物语言」步骤——立项时读项目 `general.locale`（缺省 `zh`）写入 `.spec.yaml` `locale`，用户以其他语言起草时写对应值；`--modify` 支持 `--locale <zh|en>`，未指定则保留原值。给出与 `mode` 同款的写入脚本示例。
- [ ] 3.2 `core/evolution.py` 落盘 `.spec.yaml` 时追加 `locale: <project_locale(project_root)>`（与 `title` / `title_en` 同一写入点）。
- [ ] 3.3 `spec/changes/add-english-titles-for-active-specs/.spec.yaml` 追加 `locale: en`（该 SPEC 为英文起草；不改其历史 run 记录）。

## 4. 测试

- [ ] 4.1 新增 `tests/test_spec_level_locale.py`：`read_spec_locale` 对 `zh` / `en` / 非法 / 缺失 / 文件缺失的返回值；`spec_locale` 的优先级链（SPEC 覆盖项目、无 SPEC 回退项目、空 `spec_name` 回退项目）；`/api/specs` 列表与详情的 `locale` 透传与 null 形态；晋升 lint 对 `locale: fr` 报违规、对 `en` 与缺失通过；evolution 落盘含 `locale` 行。
- [ ] 4.2 `tests/test_locale_artifact_language.py` 补充 SPEC 级用例：项目 `zh` + SPEC `locale: en` 时 `_build_prompt` 全车道、repair、code-fix 的提示词声明英文，而 self-review、evolution、code-review 周期批与 knowledge 三条车道仍声明中文。

## 5. 文档与知识页

- [ ] 5.1 `docs/help/guides/08-dashboard.md` 的「SPEC 标题按界面语言选择」小节之后新增一段：`.spec.yaml` 可选字段 `locale` 决定该 SPEC 的 agent 产物语言，优先级 SPEC → 项目 `general.locale` → `zh`；英文起草的 SPEC 应设 `locale: en`，历史 run 记录不随该字段改变。
- [ ] 5.2 `spec/knowledge/domains/spec-lifecycle/spec-chinese-title.md`（SPEC-A 已收口 `.spec.yaml` 展示字段的规则）增加 `locale` 字段规则一条：解析单源 `spec_locale`、优先级链、哪些车道按 SPEC 解析、产出侧缺省写入；`rev` 加 1，溯源段追加一行引用本 SPEC。
- [ ] 5.3 `docs/help/reference/09-config.md` 的 `general` 节：`general.locale` 的产物语言段落补 SPEC 级覆盖口径——SPEC `.spec.yaml` 可选字段 `locale` 优先于项目键，原「每条 agent 提示词……一律用项目 locale 对应的语言书写」收窄为「无 SPEC `locale` 时」；「SPEC 双语标题写入规则」的 `.spec.yaml` 字段枚举补 `locale` 一条（可选，取值 `zh` / `en`，缺省等于项目 locale，写入点 fenix-new 立项与 evolution 落盘，`--modify --locale` 可改）。
