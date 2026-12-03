# docs-claims-tests 变更规格

## ADDED Requirements

### Requirement: 配置缺省值文档断言

`tests/test_docs_claims.py` MUST 断言 `docs/help/09-config.md` 「模板值与代码缺省不一致」漂移表每一行的代码缺省列与代码实际缺省一致：`agents.impl_run_budget` → `core/pm_engine/budget.py:34`（6）、`agents.max_turns` → `core/agent_runner/runner.py:9817`（300）、`agents.daily_run_limit` → `core/agent_runner/runner.py:9578`（50）、`admin.shutdown_drain_seconds` → 代码缺省（1800，实现时定位常量定义处）。表格行按配置键名定位（禁行号锚点）。同类锚点族 MUST 含冷却期秒数承诺：保障章节文档化的冷却期数值 ↔ 代码常量（键名锚点定位）。

#### Scenario: 漂移表与代码一致时通过

- **WHEN** 漂移表各行代码缺省列与代码常量一致且文档无解析故障
- **THEN** 配置缺省断言组全部通过（零违规基线）

#### Scenario: 代码缺省变更未同步文档时失败

- **WHEN** 代码侧缺省值变更而漂移表代码缺省列未更新
- **THEN** 对应用例失败，失败消息含三元组（文档位置/代码锚点/修复方向）

#### Scenario: 文档表格结构重排时给出解析失败而非断言失败

- **WHEN** 漂移表结构变化导致配置键名行无法定位
- **THEN** 用例失败且失败消息为解析失败类（引导修解析锚点，与语义漂移消息可区分）

### Requirement: 阅读动线排序断言

测试 MUST 断言帮助文档声明的阅读动线排序语义与帮助清单排序行为一致：登记文档按 `HELP_DOC_ORDER` 清单序返回，未登记文档按文件名字典序追加末尾（`core/dashboard/routes/help_routes.py:105-106` 排序语义）。代码侧取证 MUST 取真实现（import 纯函数）或语义复刻并注释登记同步义务，MUST NOT 经 HTTP 层。

#### Scenario: 动线承诺与排序行为一致

- **WHEN** 文档化动线清单与排序函数输出一致
- **THEN** 排序断言通过

#### Scenario: 排序语义变更未同步文档时失败

- **WHEN** 排序实现变更（如新增分组排序层）而文档动线承诺未更新
- **THEN** 排序断言失败，失败消息含三元组

### Requirement: CLI 注册面断言

测试 MUST 静态扫描 `bin/fenix_cli.py` 源码文本提取 `add_parser` 注册的子命令集与各子命令 `add_argument` 旗标集，断言 `docs/help/04-cli.md` 文档化的子命令与旗标均在注册面内。MUST NOT import CLI 模块或经 subprocess 执行（副作用防线）。

#### Scenario: 文档化命令均有注册

- **WHEN** 04-cli.md 所列子命令与旗标与静态扫描注册面比对
- **THEN** 全部命中，断言通过

#### Scenario: 文档提及未注册命令时失败

- **WHEN** 04-cli.md 出现静态扫描不到的子命令或旗标
- **THEN** 断言失败，失败消息列出未注册名与其文档位置（三元组）

### Requirement: 失败消息三元组契约

每条 docs-claims 断言的失败消息 MUST 含三元组：文档位置（路径 + 锚点描述）、代码锚点（文件路径 + 符号/值）、修复方向提示（改文档或改代码的裁决指引）；解析故障 MUST 使用与断言失败可区分的消息形态。三元组形态 MUST 写入 `spec/knowledge/domains/docs-help/docs-claims.md` 纪律段作为扩展锚点的强制模板。

#### Scenario: 失败消息可独立行动

- **WHEN** 任一 docs-claims 断言失败
- **THEN** 失败消息凭自身即可定位文档锚点与代码锚点并判断修复方向，无需阅读测试源码

### Requirement: 锚点登记与扩展棘轮

`spec/knowledge/domains/docs-help/docs-claims.md` MUST 含锚点登记表（锚点名/文档位置/代码位置/状态）覆盖首批四族全部锚点，与测试用例一一对应；MUST 成文扩展纪律：新锚点先经零误报试运行周期再固化登记并转 full-suite；MUST 含与 docs_lint 的分工判据（查存在找 lint、查语义找 claims）并与 docs-lint.md 交叉引用。

#### Scenario: 登记表覆盖首批锚点

- **WHEN** 审阅 docs-claims.md 登记表
- **THEN** 四锚点族逐条在册，每条含文档位置与代码位置

#### Scenario: 扩展纪律可执行

- **WHEN** 后续贡献者欲新增锚点
- **THEN** 纪律段给出试运行→固化→full-suite 的步骤化路径
