# ADR-407：产物语言解析粒度按 SPEC 实现对象归属

date: 2026-12-17
status: accepted

## Context

ADR-405 把 agent 产物语言绑定在项目 locale（`general.locale`），与界面语言解耦。落地后暴露盲点：产物语言只能按项目统一，无法按 SPEC 区分——英文起草的 SPEC 在中文项目里，其 spec-review 摘要、实现 summary、`quality-gates.json` 的 `reason` 全是中文，与英文界面并置割裂。agent 是后台异步运行，拿不到「当前看的人用什么语言」，不能改用界面语言；正确的粒度是 SPEC 自己的工作语言：一份英文 SPEC 的产物就应当是英文。

## Decision

产物语言解析单源 `core/i18n.py::spec_locale(project_root, spec_name)`，优先级 SPEC `.spec.yaml` 的 `locale`（仅接受 `zh`/`en`）→ `project_locale` → `zh`；`.spec.yaml` 读取委托 `core/spec_mode.py::read_spec_locale`（与 `read_spec_mode` 同居同模式，非法值回退 `None`），`spec_locale` 只负责回退链。解析粒度按实现对象归属裁定：`spec_name` 存在且该 SPEC 是本次 run 的实现/评审/验证对象时按 SPEC 解析（`_build_prompt` 全车道、repair、code-fix；code-fix 周期批无 SPEC 名回退项目 locale）；无 SPEC 对象的路径（self-review、evolution 条目复核、周期 code-review）与 knowledge 三车道保持项目 locale——知识页是项目级产物。判定规则单源写进 `_locale_section` 的 docstring，后续车道接入按同一判据归类，禁各自解释。本裁定细化 ADR-405 的解析来源，不推翻其单语成文、注入段运行时声明与界面语言解耦。

## Consequences

- 新增提示词构建路径必须按实现对象归属判据归类解析粒度，归类歧义以「该 SPEC 是否本次 run 的实现/评审/验证对象」单一问句裁决。
- 读侧宽容（`locale` 非法/缺失/解析失败静默回退项目 locale，不报错），写侧由晋升 lint 承担取值硬门（`locale` 出现时必须 `zh`/`en`，缺失合法零迁移）；lint 是唯一强制点。
- SPEC 的工作语言在立项时确定（fenix-new / evolution 写当时的项目 locale），项目 locale 后续变更不回写存量 SPEC；用户以其他语言起草时显式写值，`--modify --locale` 可改。
- `/api/specs` 列表与详情透传 `locale`（string | null，键不缺位）便于排查，不加 UI；忘记设 `locale` 的英文 SPEC 仍产中文，属既有现状而非回归。
