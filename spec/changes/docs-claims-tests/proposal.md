# docs-claims-tests

## Why

五层文档同步机制的漂移检测层。P2（expand-help-docs-coverage-ux）落地的 docs_lint 是结构防线（断链/锚点/图片/哨兵存在性），docs-impact-declaration 落地的是触发防线（该改没改被声明义务拦截），但两者都回答不了语义问题：文档写下的数值、排序、命令注册面承诺是否仍然与代码一致。哨兵检测（docs_lint 内置常量表）只盯「键名在场」，盯不住「值漂移」——09-config.md 漂移表正是历史教训：模板值与代码缺省脱节数月无人发现。

docs-claims 模式把文档行为承诺抽成可执行断言：文档是 fixture，代码是真相源，断言二者一致；文档改错或代码改了没同步文档，测试直接红——活文档由此可机器证明。首批只抽四个高频、结构稳定、历史出过事的锚点族验证误报率，验证通过后按棘轮纪律扩展（节奏建议第 3 步）。

## What Changes

- 新增 `tests/test_docs_claims.py`，四锚点族（全部纯函数/常量/静态注册面，无网络无时序）：
  - 配置缺省一致性：`docs/help/09-config.md` 「模板值与代码缺省不一致」漂移表（:586-599 一带）各行的代码缺省列 ↔ 代码实际缺省（`core/pm_engine/budget.py:34` = 6、`core/agent_runner/runner.py:9578` = 50、`runner.py:9817` = 300、`shutdown_drain_seconds` 缺省 1800）；
  - 阅读动线排序：帮助 README 动线承诺 ↔ 帮助清单排序行为（`core/dashboard/routes/help_routes.py:105-106` 排序纯函数语义：清单序 + 未登记字典序追加末尾）；
  - CLI 注册面：`docs/help/04-cli.md` 文档化的子命令与旗标 ↔ `bin/fenix_cli.py` 静态扫描 `add_parser`/`add_argument` 注册面（不 import，防副作用）；
  - 冷却期数值承诺：保障章节文档化的冷却期秒数 ↔ 代码常量（实现时定位，与 docs_lint 哨兵清单同源键）。
- 知识沉淀：docs-help 域新增 `docs-claims.md`（锚点登记表 + 扩展棘轮纪律），与 docs-lint.md 交叉引用。
- 测试进 pytest full-suite。

## Capabilities

### New Capabilities

- docs-claims-tests：文档行为承诺的可执行断言首批（四锚点族 + 失败三元组契约 + 扩展登记棘轮）。

## Impact

- 受影响：tests/test_docs_claims.py（新）、spec/knowledge/domains/docs-help/（新知识页 + 域索引 + docs-lint.md 交叉引用段）。
- 不受影响：scripts/docs_lint.py（结构防线零改动，分工见 design D6）；帮助文档本体（本 SPEC 不改任何 docs/help 文件——断言的是文档现状与代码现状的一致性）；dashboard 后端与前端。
- 前置依赖：expand-help-docs-coverage-ux（docs_lint.py 哨兵清单同源、docs-lint.md 知识页、P1 分组后的稳定路径）；注意本 SPEC 断言目标含 P0 修复后的 09-config.md 漂移表与 P1 重排后的动线承诺，依赖链保证实现时文档形态已稳定。
- 运行时无迁移；full-suite 新增用例对现有流水线无破坏面（零违规基线起步）。
