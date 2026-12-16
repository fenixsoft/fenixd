# locale-artifact-language Spec

## ADDED Requirements

### Requirement: 产物语言注入段

系统 SHALL 在每条 agent 提示词的末尾（运行时注入段之后、项目级附加段之前）注入「产物语言」段，内容声明：产物（文档、描述、标题、理由、报告、台账字段）**必须**使用项目 locale 对应的语言；代码标识符、路径、命令、枚举值、JSON 键、日志与报错原文一律保持原样；引用用户或 SPEC 原文时不翻译。该段文案存放在 `core/i18n.py` 消息目录（键 `prompt.locale_artifact_language`），zh 与 en 各一条，是框架内唯一的双语文案。

#### Scenario: 中文项目
- **WHEN** 项目 `.fenix/config.yaml` 的 `general.locale` 为 `zh`（或缺省）
- **THEN** 任意车道构建出的提示词末尾含「产物语言」段，且声明产物用中文

#### Scenario: 英文项目
- **WHEN** 项目 `general.locale` 为 `en`
- **THEN** 任意车道构建出的提示词末尾含「产物语言」段，且声明产物用英文

#### Scenario: 五条专用构建路径与 knowledge 车道同样注入
- **WHEN** 分别构建 repair、self-review、evolution、code-review、code-fix 的提示词，以及 knowledge-distill、knowledge-backfill、knowledge-audit 的提示词
- **THEN** 每条提示词都含同一段「产物语言」段，内容与 `_build_prompt` 路径一致

#### Scenario: 注入段不改既有段落顺序
- **WHEN** 构建任一车道提示词
- **THEN** 既有注入段（任务进度契约、结果文件硬门等）的相对顺序与位置不变，「产物语言」段位于其末尾

### Requirement: 项目 locale 解析

系统 SHALL 以 `ConfigLoader` 读取的 `general.locale` 作为产物语言，缺省 `zh`；配置缺失、为空或非法时回退 `zh`（非法值由既有加载期校验兜底）。产物语言与 Dashboard 界面语言解耦：界面语言由宿主决定，产物语言只由项目配置决定。

#### Scenario: 配置缺失
- **WHEN** `.fenix/config.yaml` 无 `general.locale`
- **THEN** 注入段声明产物用中文

#### Scenario: 界面语言与项目语言不一致
- **WHEN** 用户以英文界面查看 `general.locale: zh` 的项目
- **THEN** agent 产物仍为中文，界面文案为英文

### Requirement: 提示词不得硬编码产物语言

`agents/*.md` 与 `core/agent_runner/prompt_builder.py` 注入段中，SHALL NOT 出现把某类产物限定为中文（或任何单一自然语言）的规则；产物语言只由「产物语言」段决定。示例中的描述性占位 SHALL 语言中立（如 `<描述>`、`<一句话理由>`）。

#### Scenario: 提示词扫描
- **WHEN** 扫描 `agents/` 目录全部 `.md` 文件与 prompt_builder 的注入段文案
- **THEN** 不存在"必须用中文""中文描述""非空中文说明"等限定产物语言的表述（SPEC 英文标题 `title_en` 与 `title` 的字段说明除外）

#### Scenario: 英文项目下的审查台账
- **WHEN** `general.locale: en` 的项目跑 code-review 车道
- **THEN** 产出的 `title` / `description` / `suggestion` 为英文，代码标识符与路径保持原样

### Requirement: 产出侧一次生成双语标题

`skills/fenix-new` 立项时 SHALL 按项目 locale 决定主标题语言并写入 `.spec.yaml` `title`，同时生成另一语言标题写入 `title_en`；evolution 条目 schema SHALL 新增可选 `title_en`，`core/evolution.py` 落盘时映射到 `.spec.yaml` `title_en`，缺失时不落该行且草稿不作废。

#### Scenario: 中文项目立项
- **WHEN** `general.locale: zh` 的项目经 /fenix-new 立项
- **THEN** `.spec.yaml` 同时含中文 `title` 与英文 `title_en`

#### Scenario: 英文项目经 evolution 立项
- **WHEN** evolution 条目携带 `title_en` 而无 `title_cn`
- **THEN** 落盘 `.spec.yaml` 含 `title_en` 行，不含 `title` 行，草稿状态不受影响

#### Scenario: evolution 条目缺 title_en
- **WHEN** evolution 条目只有 `title_cn`
- **THEN** 落盘 `.spec.yaml` 含 `title` 行、不含 `title_en` 行，草稿不作废
