# docs-claims-tests

## Why

五层文档同步机制的漂移检测层。P2（expand-help-docs-coverage-ux）落地的 docs_lint 是结构防线（断链/锚点/图片/哨兵存在性），docs-impact-declaration 落地的是触发防线（该改没改被声明义务拦截），但两者都回答不了语义问题：文档写下的数值、排序、命令注册面承诺是否仍然与代码一致。哨兵检测（docs_lint 内置常量表）只盯「键名在场」，盯不住「值漂移」——09-config.md 漂移表正是历史教训：模板值与代码缺省脱节数月无人发现。

docs-claims 模式把文档行为承诺抽成可执行断言：文档是 fixture，代码是真相源，断言二者一致；文档改错或代码改了没同步文档，测试直接红——活文档由此可机器证明。首批只抽四个高频、结构稳定、历史出过事的锚点族验证误报率，验证通过后按棘轮纪律扩展（节奏建议第 3 步）。

## What Changes

- 新增 `tests/test_docs_claims.py`，四锚点族（全部常量/登记清单/静态注册面取证，无网络无时序）：
  - 配置缺省一致性：`docs/help/09-config.md` 中按配置键名定位的「代码缺省」承诺 ↔ 代码实际缺省（`core/pm_engine/budget.py:34` = 6、`core/agent_runner/runner.py:9578` = 50、`runner.py:9817` = 300、`shutdown_drain_seconds` 缺省 1800）。落点说明：P0（fix-help-center-delivery tasks 4.2）已把 impl_run_budget/max_turns/daily_run_limit 三键移出「模板值与代码缺省不一致」漂移表（模板注释对齐后漂移已消除），三键的代码缺省承诺现居 agents 配置键表（:37-43 一带「**代码缺省 N**（模板 M）」单元格形态）；漂移表（:586-595 一带）仅剩 shutdown_drain_seconds 数值行（timeout_supervision 行为键语义指针、非数值承诺，豁免断言）；
  - 阅读动线排序：帮助 README「完整目录」表登记 ↔ `HELP_DOC_ORDER` 登记集合（编号章双向不漏不幽灵），加排序兜底语义在场断言（`core/dashboard/routes/help_routes.py:106-107` 排序键语义：清单序 + 未登记字典序追加末尾）。注意二者**有意不同序**：HELP_DOC_ORDER 按阅读动线倒挂（`core/dashboard/server.py:98-118`，06 前置于 05、16 前置于 15 等），README 目录表按章节编号序——禁止「文档目录序 == 排序输出序」断言（基线即红）；
  - CLI 注册面：`docs/help/04-cli.md` 「bin/ 辅助脚本」表中 `fenix_cli.py` 行文档化的子命令与旗标（`promote`/`reflow`/`activate`/`review`、`--project`）↔ `bin/fenix_cli.py` 静态扫描 `add_parser`/`add_argument` 注册面（不 import，防副作用）。断言面 MUST 限定该表格行：04-cli.md 其余部分是 /fenix-* skill 与其他 bin/ 脚本条目（如 fenix_spec.py 的 new/status 子命令），不在 fenix_cli.py 注册面内，全文比对必红；
  - 冷却期数值承诺：保障章节（`docs/help/07-safeguards.md`，P1 分组后为 `guides/07-safeguards.md`，键名锚点定位免疫路径漂移）文档化的冷却期秒数 ↔ 代码常量（如 `stale_code_selfheal.cooldown_window_seconds` / `cooldown_threshold` / `cooldown_duration_seconds`，`core/config.py:3298-3310` 一带类级缺省常量；实现时定值，与 docs_lint 哨兵清单同源键）。
- 知识沉淀：docs-help 域新增 `docs-claims.md`（锚点登记表 + 扩展棘轮纪律），与 docs-lint.md 交叉引用。
- 测试进 pytest full-suite。

## Capabilities

### New Capabilities

- docs-claims-tests：文档行为承诺的可执行断言首批（四锚点族 + 失败三元组契约 + 扩展登记棘轮）。

## Impact

- 受影响：tests/test_docs_claims.py（新）、spec/knowledge/domains/docs-help/（新知识页 + 域索引 + docs-lint.md 交叉引用段）。
- 不受影响：scripts/docs_lint.py（结构防线零改动，分工见 design D6）；帮助文档本体（本 SPEC 不改任何 docs/help 文件——断言的是文档现状与代码现状的一致性）；dashboard 后端与前端。
- 前置依赖：restructure-help-docs-ia（P1，README 分组结构与组内路径）与 expand-help-docs-coverage-ux（P2，scripts/docs_lint.py 哨兵清单同源、docs-lint.md 知识页）MUST 先于本 SPEC 合并——本 SPEC 硬引用两者交付物（docs-lint.md 交叉引用段、锚点 D 同源键、分组后路径），缺任一则开工即阻塞。P0（fix-help-center-delivery）已合并，其收口后的 09-config.md 形态（三键移出漂移表）即锚点 A 的断言基线。实现开工前置机械检查见 tasks 0.1：任一前置交付物缺席即停止实现，MUST NOT 改锚点凑数或代行前置 SPEC 交付。
- 运行时无迁移；full-suite 新增用例对现有流水线无破坏面（零违规基线起步）。
