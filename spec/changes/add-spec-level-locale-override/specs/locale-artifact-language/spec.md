# locale-artifact-language Spec（delta）

## MODIFIED Requirements

### Requirement: 项目 locale 解析

系统 SHALL 以单源函数 `spec_locale(project_root, spec_name)` 解析产物语言，优先级为：SPEC `.spec.yaml` 的 `locale` 字段（仅接受 `zh` / `en`）→ 项目 `general.locale` → `zh`。`.spec.yaml` 无 `locale`、字段非法、文件缺失或解析失败时 SHALL 回退到项目 locale，不报错。有 SPEC 对象的构建路径（`_build_prompt` 全车道、repair、code-fix）SHALL 按 SPEC 解析；无 SPEC 对象的路径（self-review、evolution、周期 code-review）与 knowledge 三条车道 SHALL 继续按项目 locale 解析。

#### Scenario: SPEC 显式 locale 覆盖项目 locale
- **WHEN** 项目 `general.locale` 缺省（`zh`），SPEC 的 `.spec.yaml` 写 `locale: en`
- **THEN** 该 SPEC 的 planner / implementer / verifier / spec-review 提示词末尾「产物语言」段声明产物用英文

#### Scenario: SPEC 无 locale 字段沿用项目 locale
- **WHEN** SPEC 的 `.spec.yaml` 无 `locale` 行，项目 `general.locale: en`
- **THEN** 该 SPEC 的提示词声明产物用英文

#### Scenario: 非法取值回退
- **WHEN** SPEC 的 `.spec.yaml` 写 `locale: fr`
- **THEN** 读侧回退项目 locale，提示词语言与项目 locale 一致；晋升 lint 对该 SPEC 报一条取值违规

#### Scenario: 无 SPEC 对象的路径不受影响
- **WHEN** 构建 self-review、evolution、周期 code-review 的提示词
- **THEN** 「产物语言」段仍按项目 locale 声明，与 `.spec.yaml` 的 `locale` 无关

#### Scenario: code-fix 周期批无 SPEC
- **WHEN** `_build_code_fix_prompt` 收到空 `spec_name`
- **THEN** 按项目 locale 声明，不抛错

### Requirement: 产出侧一次生成双语标题

`skills/fenix-new` 立项时 SHALL 同时写入 `.spec.yaml` `locale`（缺省等于项目 locale；以其他语言起草时写对应值；`--modify --locale <zh|en>` 可改）；evolution 落盘 `.spec.yaml` 时 SHALL 写入 `locale: <项目 locale>`。晋升 lint SHALL 对出现的 `locale` 校验取值仅限 `zh` / `en`，缺失不违规。

#### Scenario: 中文项目立项
- **WHEN** `general.locale: zh`（或缺省）的项目经 /fenix-new 立项
- **THEN** `.spec.yaml` 含 `locale: zh`

#### Scenario: 英文起草
- **WHEN** 用户以英文起草 SPEC 并要求英文产物
- **THEN** `.spec.yaml` 含 `locale: en`，该 SPEC 的后续 run 产物为英文

#### Scenario: 晋升 lint 取值校验
- **WHEN** SPEC 的 `.spec.yaml` 写 `locale: fr`
- **THEN** 晋升 lint 报违规并给出处方；写 `locale: en` 或缺失时通过

## ADDED Requirements

### Requirement: API 透传 SPEC locale

`/api/specs` 列表项与 `/api/specs/<spec>` 详情 SHALL 各含 `locale` 字段（string | null，键不缺位），取自 `.spec.yaml` `locale`，缺失或非法为 null。前端类型 SHALL 同步，不增加展示元素。

#### Scenario: 字段透传
- **WHEN** SPEC 的 `.spec.yaml` 含 `locale: en`
- **THEN** `/api/specs` 对应条目与详情返回 `"locale": "en"`

#### Scenario: 缺失为 null
- **WHEN** SPEC 的 `.spec.yaml` 无 `locale`
- **THEN** 返回 `"locale": null`，键存在
