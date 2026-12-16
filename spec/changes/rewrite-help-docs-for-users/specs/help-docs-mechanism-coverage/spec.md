# Spec Delta: help-docs-mechanism-coverage

## ADDED Requirements

### Requirement: 机制描述读者分层

docs/help 中的机制描述 SHALL 采用**用户视角两段式**：先「用户看到什么 / 该做什么」，再「机制要点」；机制要点 MUST 以用户词汇表述（状态名、配置键、界面名称、命令），不得含源码符号、源码路径、源码行号、内部 SPEC slug、日志原文与实现史叙事（形态清单见 help-docs 能力「读者身份与写作契约」）。

这些维护者视角信息 MUST 归属对应业务域能力页（`spec/knowledge/domains/<域>/<能力>.md`）的「代码锚点」与「溯源」段；help 文档 SHALL 以链接指向该能力页（仓库相对路径，属用户可打开的路径词汇）；链接以仓库相对 Markdown 形态书写，`docs_lint` 链接检查对解析后落在仓库根内且目标存在的 `.md` 放行（越出仓库根或目标不存在仍违规），帮助中心对其按路径文本呈现、不触发页内文档切换。既有「每处 MUST 附权威代码锚点（file:line 形态）」要求自本变更起由本条取代；「落位原则」「篇幅纪律」「数值与名称锚点纪律」「锚点防漂移」「结构边界」不变——写进 help 的缺省值、秒数、上限仍须实读代码核对并单源呈现。

「当前覆盖面」清单（按章的机制覆盖现状）继续有效：重写后每项机制仍须在所述章节用特征词可检到；特征词若本身是源码符号（如 `_cancelled_hold`、`whitewash_violations`），help 侧改用其用户面名称（「取消保持」「洗白不变量检查」）并保留可检索的等价描述，知识页保留符号形态。

#### Scenario: 机制描述无源码锚点但可追溯
- **WHEN** 检查 07-governance-safeguards.md「冻结即停在跑 agent」对应小节
- **THEN** 小节无 file:line、无 `add-freeze-stop-inflight-agents` slug、无函数名；以「你在列表页看到冻结标签 / 框架会终止该 SPEC 名下在跑的 run / 解冻后如何续做」组织，并含指向承载该机制的知识页链接

#### Scenario: 覆盖面特征词仍可检到
- **WHEN** 按知识页「当前覆盖面」逐章检索用户面特征词（fastlane、恢复运行、瞬断解封、质量门禁、fenix-ignore、触发受理、并行出题、取消保持、run 止损、stash 冲突三分诊等）
- **THEN** 每项在所述章节至少一处命中

#### Scenario: 数值口径纪律不变
- **WHEN** 运行 `tests/test_docs_claims.py` 与 `scripts/docs_lint.py` 哨兵检查
- **THEN** D1 / D2 冷却期承诺行与 A1–A4 配置缺省行全部通过；哨兵值仍只在基准文件出现数值口径声明
