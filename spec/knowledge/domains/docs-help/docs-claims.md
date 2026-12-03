# 文档行为承诺断言（docs-claims）

<!-- knowledge: capability=docs-claims rev=1
     sources=spec/changes/docs-claims-tests -->

docs-claims 模式：把帮助文档写下的行为承诺（数值/顺序/注册面）抽成可执行断言——**文档是 fixture，代码是真相源**，断言二者一致；文档改错或代码改了没同步文档，测试直接红，活文档由此可机器证明。这是帮助文档同步机制的语义防线：docs_lint 查结构存在性（断链/锚点/图片/哨兵键名在场），docs-impact 查触发义务，docs-claims 查**语义一致性**（值相等/顺序相等/注册面覆盖）——哨兵只盯「键名在场」，盯不住「值漂移」（09-config.md 漂移表模板值与代码缺省脱节数月无人发现的历史教训即此缝隙）。

## 规则

- **断言方向单向**：每次跑测试都从当前两态现场取证（不快照文档内容、不缓存代码值），任何一侧改动立即反映。发现漂移时修文档或修代码由当次失败裁决，断言机制不做预防性改动。
- **手写轻量解析**（与 docs_lint 同哲学）：正则/行扫描，无 markdown AST 依赖。解析锚点必须是**结构稳定面**：表格行（以配置键名完整单元格定位）、章节标题、清单行；**禁止以散文句子或行号定位**（行号随编辑漂移，散文句随措辞漂移）。表格键名按剥除强调标记后的完整单元格等值匹配（防 `impl_run_budget` 误命中 `impl_run_budget_max` 前缀键）。
- **失败消息三元组（强制模板）**：每条断言失败消息必含 ① 文档位置（路径 + 锚点描述，如「09-config.md 漂移表 admin.shutdown_drain_seconds 行」）、② 代码锚点（路径 + 符号 + 值，如 `core/pm_engine/budget.py DEFAULT_IMPL_RUN_BUDGET = 6`）、③ 修复方向提示（改文档或改代码的裁决指引）。解析故障 MUST 使用与断言失败可区分的消息形态（「解析失败：」前缀 + DocsParseError 类，引导修解析锚点而非改文档凑数）——实现见 `tests/test_docs_claims.py`（triple_message / DocsParseError）。
- **flake 防线（纯取证面）**：允许模块常量、模块级登记清单（import `HELP_DOC_ORDER` 先例 `tests/test_help_doc_registry.py`）、静态源码扫描；禁止网络、文件系统时序、随机、import `bin/fenix_cli.py`（模块级副作用风险，静态扫描源码文本足够）、subprocess、HTTP 层取证。排序逻辑是 handler 实例方法（非纯函数），「抽出可注入测试」式改造触碰 core/dashboard 超出声明面禁止——以静态扫描排序键表达式 + 测试内复刻执行自证替代。
- **与 docs_lint 分工**（结构 vs 语义，运行面分离）：docs_lint 查结构存在性且挂收尾自检车道，docs-claims 查语义一致性且进 pytest full-suite；两脚本独立、知识页交叉引用但不共享代码（lint 是路径图遍历，claims 是表格/清单解析）。**分工判据：查「存在吗」找 lint（docs-lint 能力页），查「对吗」找 claims（本页）**。

## 锚点登记表

登记表与测试用例一一对应（登记行无用例 = 违规形态，用例无登记行同样违规）：

| 锚点 | 文档位置 | 代码位置 | 状态 |
| --- | --- | --- | --- |
| A1 agents 键表 impl_run_budget | `docs/help/reference/09-config.md` agents 配置键表「代码缺省 N（模板 M）」单元格行 | `core/pm_engine/budget.py` DEFAULT_IMPL_RUN_BUDGET（6） | active |
| A2 agents 键表 max_turns | 同上键表行 | `core/agent_runner/runner.py` _clamped_max_turns 缺省参数（300） | active |
| A3 agents 键表 daily_run_limit | 同上键表行 | `core/agent_runner/runner.py` agents.daily_run_limit 读点缺省（50） | active |
| A4 漂移表 shutdown_drain_seconds | 同文档「模板值与代码缺省不一致」漂移表行（代码缺省列） | `core/config.py` shutdown_drain_raw 字面量（无具名常量，两分支均 1800）；timeout_supervision 行为键语义指针非数值承诺、豁免断言 | active |
| B1 README 目录集合 | `docs/help/README.md`「## 目录」分组表（登记路径集合） | `core/dashboard/server.py` HELP_DOC_ORDER（集合双向不漏不幽灵；README.md 自身豁免；两序有意不同、禁序相等断言） | active |
| B2 排序兜底语义 | README 目录承诺的阅读动线排序 | `core/dashboard/routes/help_routes.py` docs.sort 排序键（清单序 + 未登记字典序追加末尾）；静态扫描 + 复刻执行自证 | active |
| C1 CLI 注册面 | `docs/help/reference/04-cli.md`「bin/ 辅助脚本」表 fenix_cli.py 行（断言面限定该行） | `bin/fenix_cli.py` add_parser 子命令集 + add_argument 旗标集静态扫描（⊆ 方向，不 import 不 subprocess） | active |
| D1 冷却期三键 | `docs/help/guides/07-governance-safeguards.md` cooldown_window_seconds（缺省 1800s）/ cooldown_threshold（缺省 3）/ cooldown_duration_seconds（缺省 600s）键名行 | `core/config.py` STALE_CODE_SELFHEAL_COOLDOWN_WINDOW_SECONDS_DEFAULT（1800）/ STALE_CODE_SELFHEAL_COOLDOWN_THRESHOLD_DEFAULT（3）/ STALE_CODE_SELFHEAL_COOLDOWN_DURATION_SECONDS_DEFAULT（600） | active |
| D2 唤起冷却（哨兵同源键） | 同文档 admin.escalation_cooldown_minutes「默认 60 分钟」承诺行 | `core/config.py` escalation_cooldown_minutes 读点缺省（60.0，_num ... float） | active |

## 扩展棘轮（先验证后固化）

新锚点 MUST 按以下步骤固化，禁止一次性大范围铺开（误报率未验证的语义断言会训练团队忽略红灯）：

1. **试运行**：新锚点先以非 full-suite 方式试运行（如 `python3 -m pytest tests/test_docs_claims.py -k <新用例>` 手动执行），观察一个完整迭代周期零误报；
2. **固化**：零误报后在 `tests/test_docs_claims.py` 固化用例（三元组模板强制、解析失败/断言失败两形态可区分），并在本页登记表加行（状态 active）；
3. **转 full-suite**：随套件执行，纳入回归门；
4. **对账**：登记表与测试用例一一对应——登记行无用例、用例无登记行均为违规形态，知识页审阅时人工把关。

## 代码锚点

- 断言测试单源：`tests/test_docs_claims.py`（locate_table_row / triple_message / DocsParseError）
- 阅读动线清单单源：`core/dashboard/server.py`（HELP_DOC_ORDER）
- 排序兜底容错：`core/dashboard/routes/help_routes.py`（docs.sort key）
- 结构防线（分工对照）：`scripts/docs_lint.py`（见 docs-lint 能力页 docs-lint.md）
- 注册守卫（集合一致性先行动线）：`tests/test_help_doc_registry.py`

## 溯源

- 2026-12-03 docs-claims-tests（spec/changes/docs-claims-tests/） — 建立本能力：四锚点族首批断言（配置缺省一致性/阅读动线排序/CLI 注册面/冷却期数值承诺）、失败三元组契约、扩展棘轮纪律、与 docs_lint 的分工判据（查存在找 lint、查语义找 claims）
