# spec-chinese-title Spec（delta）

## MODIFIED Requirements

### Requirement: 立项中文标题生成与存储

系统 SHALL 将 SPEC 展示标题存为 `.spec.yaml` 两个字段：`title`（项目 locale 语言的展示标题，字段名与既有读侧/lint 兼容）与 `title_en`（英文标题，可选）。/fenix-new 通道按项目 locale 决定 `title` 的语言并同时给出另一语言标题；evolution 通道 `title` 仍由条目 `title_cn` 映射（中文），新增可选 `title_en` 落盘补英文标题，缺失省略该行、草稿不作废（英文项目经 evolution 立项的主标题语言决策不在本 SPEC 范围）；存量 SPEC 允许只有 `title`。长度纪律（中文 5-25 字、英文 5-80 字符）只约束生成侧，读侧与 API 不做长度校验。

#### Scenario: 双字段存储
- **WHEN** `/fenix-new` 在 `general.locale: zh` 的项目立项
- **THEN** `.spec.yaml` 含 `title`（中文）与 `title_en`（英文）两行，均为 YAML plain scalar 安全形态

#### Scenario: 存量单字段兼容
- **WHEN** 读取只有 `title`、没有 `title_en` 的存量 `.spec.yaml`
- **THEN** 读侧返回 `title` 原值、`title_en` 为 null，不报错

### Requirement: 读侧归档回退与 API 透传

`core/dashboard/data/spec_docs.py` SHALL 在既有 `read_spec_title` 旁提供 `read_spec_titles`，同一次 yaml 解析返回 `title` 与 `title_en`（活跃优先、归档回退、缓存键共用的语义不变）；`read_spec_title` 保留为薄包装。`/api/specs` 列表项与 `/api/specs/<spec>` 详情 SHALL 各含 `title` 与 `title_en` 两个字段（string | null，缺失为 null 且键不缺位）。

#### Scenario: 归档 SPEC 的双语标题
- **WHEN** 读取 `spec/archive/<日期-名>/.spec.yaml` 含 `title` 与 `title_en`
- **THEN** `/api/specs` 对应条目两字段均为原值

#### Scenario: 缺失字段键不缺位
- **WHEN** 某 SPEC 的 `.spec.yaml` 无 `title_en`
- **THEN** `/api/specs/<spec>` 返回 `"title_en": null`

## ADDED Requirements

### Requirement: Dashboard 按界面语言选择标题与容错

Dashboard 前端 SHALL 以单源函数 `utils/specTitle.ts::pickSpecTitle(fields, name, locale)` 选择标题：英文界面取 `title_en`，中文界面取 `title`；当前语言标题缺失时取另一语言标题；两种标题都缺失时不渲染副标题行（主行已显示 spec name）。列表页两处（桌面表格与移动卡片）与详情页一处 SHALL 统一使用该函数。名称搜索的匹配文本 SHALL 同时包含两种标题。

#### Scenario: 英文界面显示英文标题
- **WHEN** 界面 locale 为 `en`，SPEC 同时有 `title` 与 `title_en`
- **THEN** 列表页副标题与详情页标题行显示 `title_en`

#### Scenario: 英文标题缺失回退中文
- **WHEN** 界面 locale 为 `en`，SPEC 只有 `title`
- **THEN** 副标题显示中文 `title`

#### Scenario: 两种标题都缺失
- **WHEN** SPEC 的 `title` 与 `title_en` 都为空
- **THEN** 列表与详情不渲染副标题行，主行显示 spec name，与现状一致

#### Scenario: 搜索命中另一语言标题
- **WHEN** 界面 locale 为 `en`，用户以中文标题关键字搜索
- **THEN** 该 SPEC 出现在结果中

### Requirement: 晋升 lint 策略

晋升 lint SHALL 保持 `title` 必填（缺失即违规）；`title_en` 缺失 SHALL 只记告警、不计入 violations、不阻塞晋升。lint 的处方文案 SHALL 语言中立，并指引同时补齐两种标题。

#### Scenario: 只有 title
- **WHEN** SPEC 的 `.spec.yaml` 只有 `title`
- **THEN** 晋升通过，日志出现一条 `title_en` 缺失告警

#### Scenario: 两种标题齐备
- **WHEN** SPEC 的 `.spec.yaml` 含 `title` 与 `title_en`
- **THEN** 晋升通过且无告警
