# ADR-408：SPEC 元数据默认值由脚手架机械写入

date: 2026-12-17
status: accepted

## Context

`.spec.yaml` 可选元数据字段（`title_en`、`locale` 等）的写入义务此前交由起草 agent：fenix-new 技能文本要求立项时补写，框架只在取值非法时拦截，字段缺失为保零迁移视为合法。技能文本是对 LLM 的软约束，漏网已经实际发生：某项目全文英文起草的 SPEC 既缺 `title_en` 也缺 `locale`，英文界面下标题回落中文、agent 产物语言与 SPEC 语言错位。规则都在，只是依赖 agent 自觉。

## Decision

凡项目可机械推导的 SPEC 元数据默认值，一律在脚手架写入点 `core/spec_gen.py::new_change` 机械写入（`locale: <project_locale>` 为先例：局部导入防环，导入或解析失败 fail-open 回退 `zh`），不依赖技能文本的软约束；起草 agent 的义务收窄为「以非缺省值立项时改写该行」，`--modify` 通道语义不变。字段缺失保持零迁移合法（读侧回退链兜底行为正确），漏网由晋升 lint 告警暴露（缺失只留痕不拦截，取值非法仍违规）。

## Consequences

- 后续新增可机械推导的元数据字段时，默认值落 `new_change` 脚手架，而不是把写入义务追加进 fenix-new 技能文本；技能文本退化为改写指引。
- 存量 SPEC 不迁移：字段缺失合法，读侧回退保证行为正确；漏网经晋升告警与回填脚本跨项目 `report` 可见，不静默。
- 脚手架默认值可能与实际起草语言不一致（agent 忘改写），产物语言错位风险不劣于字段完全缺失，且有告警与跨项目盘点兜底暴露。
