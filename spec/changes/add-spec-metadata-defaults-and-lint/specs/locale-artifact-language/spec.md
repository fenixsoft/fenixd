# locale-artifact-language Spec（delta）

## MODIFIED Requirements

### Requirement: 产出侧一次生成双语标题

`core/spec_gen.py::new_change` 创建 SPEC 脚手架时 SHALL 在 `.spec.yaml` 默认写入 `locale: <项目 locale>`（经 `project_locale` 解析，缺省 `zh`），使"项目与 SPEC 同语言"的常见情形不依赖起草 agent 自觉执行；起草 agent 以其他语言起草时改写该行。晋升 lint 对 `.spec.yaml` 缺失 `locale` SHALL 记一条告警（不计入 violations、不阻塞晋升），与 `title_en` 缺失告警同款；`locale` 出现且取值非法仍为违规。

#### Scenario: 脚手架默认写入项目 locale
- **WHEN** 在无 `general.locale`（缺省 `zh`）的项目执行 `fenix_spec.py new <name>`
- **THEN** 生成的 `.spec.yaml` 含 `locale: zh` 行

#### Scenario: 英文项目脚手架
- **WHEN** 在 `general.locale: en` 的项目执行 `fenix_spec.py new <name>`
- **THEN** 生成的 `.spec.yaml` 含 `locale: en` 行

#### Scenario: 缺失 locale 只告警
- **WHEN** 晋升 lint 检查一个无 `locale` 行的 `.spec.yaml`
- **THEN** 晋升通过，日志出现一条 `locale` 缺失告警；取值非法时仍报违规
