## Context

- SPEC-A 落地后的解析链：`core/i18n.py::project_locale(project_root)` 读 `general.locale`（缺省 `zh`），`prompt_builder._locale_section()` 与 knowledge 三条车道的拼装方都直接调它；注入段文案键 `prompt.locale_artifact_language`。
- `_locale_section()` 共六个调用点：`_build_prompt`（有 `spec_name`）、`_build_repair_prompt`（有 `spec_name`）、`_build_code_fix_prompt`（有 `spec_name`）、`_build_self_review_prompt`（token，无 SPEC）、`_build_evolution_prompt`（有 `spec_name` 但语义是"被复核的条目"而非实现对象）、`_build_code_review_prompt`（周期审查，无 SPEC）。
- `.spec.yaml` 已有同类可选字段的读取先例：`core/spec_mode.py::read_spec_mode`（`yaml.safe_load`，缺省/非法回退 `full`），`/api/specs` 列表项透传 `mode`。
- 晋升 lint 对 `.spec.yaml` 的既有校验：`title` 必填、`title_en` 缺失告警（SPEC-A）。
- SPEC-B 当前 `.spec.yaml`：`mode: fast-track`、`title`、`title_en`，无 `locale`；其历史 run 的 summary / `reason` 为中文。

## Goals / Non-Goals

**Goals**

- G1：产物语言可按 SPEC 指定；英文 SPEC 的后续 run 产物为英文。
- G2：零迁移：没有 `locale` 的 SPEC 行为与 SPEC-A 落地后完全一致。
- G3：`locale` 的写入有产出侧保障（fenix-new / evolution），新 SPEC 默认带上该字段。
- G4：解析单源、可审计：一个函数、一条优先级链、API 透传。

**Non-Goals**

- 不做语言自动检测（启发式中英字符比例对含大量英文代码块的中文 SPEC 会误判；显式字段确定）。
- 不改界面语言、不改注入段文案、不翻译历史 run 记录。
- 不把 knowledge 车道改为按 SPEC 解析（知识页是项目级产物）。
- 不在 Dashboard 增加 `locale` 的展示 UI（只透传字段）。

## Decisions

- **D1 解析单源 `core/i18n.py::spec_locale(project_root, spec_name)`。** 优先级 SPEC `.spec.yaml locale` → `project_locale` → `zh`。`.spec.yaml` 的读取委托 `core/spec_mode.py::read_spec_locale`（与 `read_spec_mode` 同居、同一 yaml 解析模式、非法值回退 `None`），`spec_locale` 只负责回退链。`project_locale` 保留不动，knowledge 车道与无 SPEC 语境的路径继续用它。
- **D2 哪些路径按 SPEC 解析。** `spec_name` 存在且该 SPEC 是本次 run 的**实现/评审/验证对象**时按 SPEC 解析：`_build_prompt`（全部车道，含 planner-plan / planner-judge / implementer / fast-track / verifier / spec-review / administrator / arbiter / dispute-judge）、`_build_repair_prompt`、`_build_code_fix_prompt`（修复轮的 `spec_name` 是失败用例所属 SPEC，若为周期批无 SPEC 则回退项目 locale）。无 SPEC 对象的路径保持项目 locale：`_build_self_review_prompt`、`_build_evolution_prompt`（条目复核，不是实现某 SPEC）、`_build_code_review_prompt`（周期审查）。判定规则写进 `_locale_section` 的 docstring，避免后续车道接入时各自解释。
- **D3 产出侧缺省等于项目 locale。** fenix-new 立项时读 `project_locale`，写入 `locale: <值>`；用户以其他语言起草时（如本次 SPEC-B）写对应值；`--modify --locale <zh|en>` 可改，不改则保留。evolution 落盘 `.spec.yaml` 时写 `locale: <project_locale>`。这样"项目是中文、SPEC 也是中文"的常见情形零感知，英文 SPEC 是显式例外。
- **D4 lint 只校验取值，不校验存在。** `locale` 缺失合法（零迁移）；出现时取值必须在 `zh`/`en`，否则违规并给出处方。读侧 `read_spec_locale` 对非法值回退 `None`（走项目 locale），lint 是写侧硬门。
- **D5 API 透传不加 UI。** `/api/specs` 列表项与详情新增 `locale`（string | null，键不缺位），前端类型同步；不加徽章或筛选，避免扩面。
- **D6 SPEC-B 的 `.spec.yaml` 由本 SPEC 设 `locale: en`。** 它是 Deliverables 里的 `modify` 条目；设置后其后续 run（复评、修复、验证）产物为英文，历史中文记录不动。

## Risks / Trade-offs

- **忘记设 `locale` 的英文 SPEC 仍产中文**：与 SPEC-A 落地后现状一致，不是回归；产出侧已写缺省值，用户用英文起草时 fenix-new 会按起草语言写入，漏网概率低；`/api/specs` 透传便于排查。
- **evolution 与 fenix-new 写入值与用户预期不一致**：两者都写"当时的项目 locale"，之后项目 locale 改了不会回写；属预期（SPEC 的工作语言在立项时确定），`--modify --locale` 可改。
- **code-fix 周期批没有 SPEC**：`_build_code_fix_prompt` 的 `spec_name` 可能为空，`spec_locale` 对空名直接走项目 locale，不抛错。
- **与 SPEC-A 的契约测试重叠**：SPEC-A 的 `tests/test_locale_artifact_language.py` 断言"三种项目 locale 配置下各路径语言正确"，本 SPEC 在其中补 SPEC 级用例，不另起重复断言。
