# 验证报告：docs-claims-tests

> ⚠️ 本报告由框架于 2026-12-03T07:19:51Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-03T07:18:46.409152+00:00+run-result@mtime1796282331684879495

## 结论：✅ 通过（verified）

**状态：verified — 8/8 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 8/8 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 8 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 4.60M |
| 本链增量 Token（输出） | 0.07M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| docs-claims-suite-green | 零违规基线全绿：tests/test_docs_claims.py 整体通过（R1/R2/R3/R4/R5 正向 Scenario 汇总；R1 Scenario 1「漂移表与代码一致时通过」、R2 Scenario 1「集合一致且兜底语义成立」、R3 Scenario 1「文档化命令均有注册」的正向面）。断言 9 个用例全 PASSED、无 failed 记录（-v 无 -q，保 PASSED 行输出形态；实测基线 9 passed in 0.11s，全输出无 failed 字样）。出处：tests/test_docs_claims.py:223-511（9 用例）、core/pm_engine/budget.py DEFAULT_IMPL_RUN_BUDGET、core/config.py:3173 STALE_CODE_SELFHEAL_COOLDOWN_WINDOW_SECONDS_DEFAULT。本场景为其余注入场景的前置基线。 | pass | 0/4 | - |
| docs-claims-agent-key-drift-triple | 值漂移注入→三元组失败消息（R1 Scenario 2「代码缺省变更未同步文档时失败」 + R4 三元组契约）：探针把 docs/help/reference/09-config.md agents 键表 impl_run_budget 行「代码缺省 6」篡改为 99（单行唯一命中才注入），跑 test_config_agent_key_defaults_match_code 断言转红，且失败消息同时含「[docs-claims 断言失败]」头、文档位置（agents 配置键表）、代码锚点（DEFAULT_IMPL_RUN_BUDGET）、修复方向四要素、不含「解析失败：」前缀（与解析故障可区分）；finally 恢复原文后单用例回绿（回归点：注入前后状态对比）。出处：docs/help/reference/09-config.md:51、tests/test_docs_claims.py:223-243（triple_message :164-175）。 | pass | 0/10 | - |
| docs-claims-parse-failure-distinct | 结构重排注入→解析失败形态与断言失败可区分（R1 Scenario 3「文档表格结构重排时给出解析失败而非断言失败」 + R4 解析故障消息形态条款）：探针从 09-config.md「## 模板值与代码缺省不一致」漂移表删除 admin.shutdown_drain_seconds 行（模拟表格结构重排），跑 test_config_drift_table_shutdown_drain_matches_code 断言失败消息为解析失败类（「解析失败：」前缀、含失配键名与修解析锚点指引、指向 tests/test_docs_claims.py）、不含「[docs-claims 断言失败]」三元组头（两类消息机械可区分）；finally 恢复后回绿。出处：09-config.md 漂移表行、tests/test_docs_claims.py:92-101（require_table_row→DocsParseError）。 | pass | 0/8 | - |
| docs-claims-catalog-set-mismatch-triple | README 目录集合失配注入→三元组失败 + 阅读动线排序正向（R2 Scenario 2「集合失配致失败含三元组」 + R2 Scenario 1 正向面）：探针在帮助 README 目录表 01 行注入幽灵链接 zzz-ghost-catalog.md（模拟目录表新增章节未登记 HELP_DOC_ORDER），跑 test_readme_catalog_matches_help_doc_order 断言转红且消息含三元组头、幽灵清单（幽灵: ['zzz-ghost-catalog.md']）与代码锚点 HELP_DOC_ORDER；finally 恢复后正向跑 B 族三用例（readme_catalog / sort_key / unregistered_doc）3 passed——目录集合双向一致、排序键「清单序+字典序追加」语义在场并复刻自证成立（禁序相等断言的边界由用例自身保证，本场景不断言两序相等）。出处：docs/help/README.md:23「## 目录」、core/dashboard/server.py HELP_DOC_ORDER、tests/test_docs_claims.py:296-380。 | pass | 0/8 | - |
| docs-claims-sort-semantics-drift-triple | 排序实现变更注入→三元组失败（R2 Scenario 2「排序语义变更未同步文档时失败」的排序实现侧）：探针把 core/dashboard/routes/help_routes.py:126 排序键「(清单序, 名称次键)」两元素交换为「(名称, 清单序)」（模拟新增/改变排序层致「清单序+未登记字典序追加」语义不在场），跑 test_help_routes_sort_key_semantics_present 断言静态扫描转红、消息含三元组头与「排序键表达式未命中」及代码锚点路径；finally 恢复后回绿（回归点）。排序逻辑是 handler 实例方法、抽函数改造超声明面禁止，取证面=静态扫描+复刻执行自证（design D3）。出处：core/dashboard/routes/help_routes.py:126、tests/test_docs_claims.py:333-365。 | pass | 0/7 | - |
| docs-claims-cli-unregistered-name-triple | 文档提及未注册命令注入→三元组失败 + CLI 注册面正向（R3 Scenario 2「文档提及未注册命令时失败」 + R3 Scenario 1 正向面）：探针在 04-cli.md「bin/ 辅助脚本」表 fenix_cli.py 行注入未注册子命令 `ghost-cmd`（该行唯一锚点串「（晋升草稿）」命中唯一才注入），跑 test_cli_doc_row_within_registered_surface 断言静态扫描注册面比对转红、消息含三元组头、「未注册:」清单含 ghost-cmd 与文档位置/注册面路径；finally 恢复后单用例回绿（正向=文档化 promote/reflow/activate/review/--project 均在注册面内）。断言面限定该表格行（其余 /fenix-* skill 条目不在 fenix_cli.py 注册面内），不 import 不 subprocess（design D3 副作用 防线）。出处：docs/help/reference/04-cli.md:71、bin/fenix_cli.py add_parser/add_argument、tests/test_docs_claims.py:386-430。 | pass | 0/7 | - |
| docs-claims-cooldown-drift-triple | 冷却期数值漂移注入→三元组失败（R1「同类锚点族 MUST 含冷却期秒数承诺」的漂移检出面）：探针把 docs/help/guides/07-governance-safeguards.md cooldown_window_seconds 键名行「缺省 1800s」篡改为 9999s（唯一锚点串命中唯一才注入），跑 test_safeguards_cooldown_values_match_code 断言文档承诺↔代码常量比对转红、消息含三元组头、文档侧承诺值 9999 与代码锚点常量名 STALE_CODE_SELFHEAL_COOLDOWN_WINDOW_SECONDS_DEFAULT；finally 恢复后回绿。键名锚点定位免疫路径/行号漂移，四键断言面含三 stale_code_selfheal 键 + 与 docs_lint 哨兵清单同源键 admin.escalation_cooldown_minutes。出处：07-governance-safeguards.md:129、core/config.py:3173、tests/test_docs_claims.py:439-485。 | pass | 0/8 | - |
| docs-claims-knowledge-registry-ratchet | 知识页登记表与纪律成文检查（R5 Scenario 1「登记表覆盖首批锚点」 + R5 Scenario 2「扩展纪律可执行」 + R4「三元组形态写入知识页纪律段」）：静态检查 spec/knowledge/domains/docs-help/docs-claims.md——锚点登记表覆盖首批四族全部锚点（A1-A4/B1-B2/C1/D1-D2 九行、各行含文档位置与状态=active，与 tests/test_docs_claims.py 的 9 个 def test_ 一一对应）；三元组强制模板（文档位置/代码锚点/修复方向）与解析失败可区分形态（DocsParseError）成文；扩展棘轮三步（试运行→固化→full-suite）步骤化路径在场；与 docs_lint 分工判据（查存在找 lint、查语义找 claims）及 docs-lint.md 侧 docs-claims 交叉引用互链。出处：docs-claims.md 登记表「锚点登记表」节、棘轮节；tests/test_docs_claims.py 9 用例。 | pass | 0/10 | - |

## 本轮场景集变更

当前稳定场景集共 8 个（第 1 轮）。

- 首轮写入 8 个场景

