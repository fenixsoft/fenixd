# Design — docs-claims-tests

## Context

漂移检测层的语义防线。docs_lint（P2）查结构（链接/锚点/图片/键名在场），docs-impact（前置 SPEC）查义务（声明-执行闭环），本 SPEC 查数值与行为承诺的语义一致性。首批四锚点族均为历史出过事或高频引用面：09-config.md 漂移表（模板值 vs 代码缺省脱节的病灶区）、阅读动线排序（帮助中心首屏体验的核心承诺）、CLI 注册面（04-cli.md 是用户入门第一站）、冷却期数值（治理承诺的硬数字）。实现时点在依赖链（P0→P1→P2）之后，文档形态为分组路径稳定版。

## Goals / Non-Goals

- Goals：四锚点族零误报基线；失败消息可行动（三元组）；扩展纪律成文（棘轮）；知识页登记表。
- Non-Goals：改任何 docs/help 文件（断言现状一致性，发现漂移时修文档或修代码由当次失败裁决，不在本 SPEC 范围内预防性改动）；扩展到全量文档承诺（首批验证误报率后按棘轮扩）；docs_lint 结构检查能力复刻；覆盖 17-safety-privacy 等新章内容（其语义断言属后续扩展批次）。

## Decisions

### D1 文档为 fixture，代码为真相源，断言方向单向

每个锚点：解析文档中的承诺（数值/顺序/注册名）→ 对代码求证（读常量/调纯函数/静态扫描源码）→ 断言相等。单向的含义：测试不反向生成文档、不缓存代码值快照——每次跑测试都从当前两态现场取证，任何一侧改动立即反映。Alternatives：快照式（记录文档内容 hash）——弃，无法定位漂移侧且维护成本高；人工 review 清单——弃，即回到自觉。

### D2 手写轻量解析，锚点选稳定结构禁散文句

解析用正则/行扫描（与 docs_lint 同哲学），无 markdown AST 依赖。解析锚点必须是结构稳定面：表格行（以配置键名或表头定位）、fenced yaml 块、清单行；禁止以散文句子或行号定位（行号随编辑漂移，散文句随措辞漂移）。例：agents 配置键表按「含 `impl_run_budget` 的表格行」定位，漂移表按「含 `shutdown_drain_seconds` 的表格行」定位，冷却期按「含配置键名的表格行」定位，不按「第 586 行」定位。

### D3 flake 防线：纯取证面清单

允许的取证面：模块常量（`core/pm_engine/budget.py:34` 等）、模块级登记清单（`core/dashboard/server.py:100 HELP_DOC_ORDER`，import 先例见 `tests/test_help_doc_registry.py`）、静态源码扫描（`bin/fenix_cli.py` 的 `add_parser`/`add_argument` 调用面；`help_routes.py` 的排序键表达式）。禁止：网络、文件系统时序、随机、执行 CLI 进程（import fenix_cli 或 subprocess 均禁——import 有模块级副作用风险，静态扫描源码文本足够）。排序兜底语义断言：import `HELP_DOC_ORDER` 清单 + 静态扫描 `help_routes.py:106-107` 排序键表达式（`order.get(...)` + `len(order)` 形态）锁定「清单序 + 未登记字典序追加」语义在场，并在测试内对该排序键复刻执行（HELP_DOC_ORDER + 合成未登记名）自证语义成立。注：排序逻辑是 handler 实例方法 `_api_help_docs`（含 docs/help 目录枚举，非纯函数），「抽出可注入测试」式改造会触碰 core/dashboard——超出本 SPEC Impact 声明面（dashboard 不受影响），禁止。

### D4 失败消息三元组契约

每条断言失败消息必含：文档位置（文件路径 + 锚点描述，如 `docs/help/09-config.md 漂移表 agents.impl_run_budget 行`）、代码锚点（如 `core/pm_engine/budget.py:34 DEFAULT_IMPL_RUN_BUDGET = 6`）、修复方向提示（「文档值过时则改文档；代码有意变更则更新文档漂移表」）。三元组是扩展锚点时的强制模板（写入 docs-claims.md 纪律段）。

### D5 扩展棘轮：先验证后固化

首批四族在 docs-claims.md 登记表各占一行（锚点名/文档位置/代码位置/状态=active）。扩展纪律成文：新锚点 MUST 先以非 full-suite 方式试运行观察一个完整迭代周期零误报，再固化进登记表并转 full-suite；登记表与测试用例一一对应（登记行无用例=违规形态，知识页审阅时人工把关）。 Alternatives：一次性大范围铺开——弃，误报率未验证的语义断言会训练团队忽略红灯。

### D6 与 docs_lint 分工：结构 vs 语义，运行面分离

docs_lint 查结构存在性（链接可达/锚点存在/图片在场/键名在场）且挂收尾自检车道；docs-claims 查语义一致性（值相等/顺序相等/注册面覆盖）且进 pytest full-suite。两脚本独立、知识页交叉引用但不共享代码（解析工具函数各自的形态不同：lint 是路径图遍历，claims 是表格/清单解析）。分工判据写进 docs-claims.md：查「存在吗」找 lint，查「对吗」找 claims。

## Risks / Trade-offs

- [文档措辞重排导致解析锚点失效（测试红但非语义漂移）] → D2 结构锚点 + 失败三元组区分「解析失败」与「断言失败」两类消息；解析失败消息引导修解析锚点而非改文档。
- [四锚点覆盖面小，漂移仍可从缝隙漏过] → 首批定位是误报率验证而非完备防线；漏过面由评审门（docs-sync-gates）与周期体检兜底，棘轮逐步收紧。
- [冷却期常量代码位置实现时才定位，SPEC 给不出精确行号] → 锚点 D 的代码侧锚点在实现任务中定位并以「文档键名 → 代码常量」映射登记进 docs-claims.md，SPEC 层面承诺键名语义而非行号。

## Migration Plan

1. 解析工具 + 三元组 helper + 首批锚点 A/D（数值类，最稳）。
2. 锚点 B/C（行为/注册面类）。
3. full-suite 接入 + 知识页登记 + 零违规基线确认。

## Open Questions

- 无。
