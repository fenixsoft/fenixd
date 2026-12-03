## Deliverables

```yaml
- path: tests/test_docs_claims.py
  kind: new
- path: spec/knowledge/domains/docs-help/docs-claims.md
  kind: new
- path: spec/knowledge/domains/docs-help/_domain.md
  kind: modify
- path: spec/knowledge/domains/docs-help/docs-lint.md
  kind: modify  # P2（expand-help-docs-coverage-ux）按前置依赖先合并，该文件届时已在主树，本 SPEC 补交叉引用段属修改；若开工时缺席即违反前置依赖（见 0.1，停止实现）
```

## 0. 开工前置检查

- [x] 0.1 主树在场性核验：`scripts/docs_lint.py` 与 `spec/knowledge/domains/docs-help/docs-lint.md`（P2 交付物）在场、README 完整目录为分组结构版（P1 交付形态）。任一缺席 = 前置依赖未满足，停止实现并报告，MUST NOT 改锚点凑数或代行前置 SPEC 交付。

## 1. 测试基建（tests/test_docs_claims.py）

- [x] 1.1 解析工具函数：markdown 表格按键名取行（`表格行定位(文本, 键名) -> 行文本 | None`）、清单项提取；解析失败与断言失败两类异常/消息形态可区分（design D2/D4）
- [x] 1.2 失败三元组 helper：`(doc_pos, code_anchor, fix_hint) -> 消息文本` 统一格式，供全部锚点族复用

## 2. 锚点族 A：配置缺省一致性

- [x] 2.1 解析 docs/help/09-config.md 两处缺省承诺面：agents 配置键表（:37-43 一带，键名定位行，从「**代码缺省 N**（模板 M）」单元格提取 N）三键（impl_run_budget/max_turns/daily_run_limit）+ 「模板值与代码缺省不一致」漂移表 shutdown_drain_seconds 行（timeout_supervision 行为键语义指针非数值，豁免并注释登记）
- [x] 2.2 四键断言：impl_run_budget ↔ core/pm_engine/budget.py:34（6）、max_turns ↔ runner.py:9817（300）、daily_run_limit ↔ runner.py:9578（50）、shutdown_drain_seconds ↔ 代码缺省（1800，实现时定位常量定义处并在测试注释登记）
- [x] 2.3 解析失败场景自测（表格缺行/缺列→解析失败消息类）

## 3. 锚点族 B：阅读动线排序

- [x] 3.1 README「完整目录」表（结构锚点，P1 分组版同名表）提取登记章集合（编号章 + 路径），与 HELP_DOC_ORDER 集合双向比对（不漏不幽灵）；禁序相等断言（HELP_DOC_ORDER 有意动线倒挂：06 前置 05、16 前置 15 等，core/dashboard/server.py:98-118 注释明示，README 目录表按编号序）
- [x] 3.2 排序兜底语义断言：import core.dashboard.server.HELP_DOC_ORDER（先例 tests/test_help_doc_registry.py）+ 静态扫描 help_routes.py:106-107 排序键表达式（order.get(...) + len(order) 形态）锁定语义在场，并在测试内复刻排序键执行（HELP_DOC_ORDER + 合成未登记名）自证清单序/字典序追加成立；handler 方法非纯函数、抽函数改 core/dashboard 超出 Impact 声明面（禁止），注释登记同步义务进 docs-claims.md；禁 HTTP 层取证
- [x] 3.3 未登记文档兜底行为断言（order.get(name, len(order)) 语义）

## 4. 锚点族 C：CLI 注册面

- [x] 4.1 静态扫描 bin/fenix_cli.py 源码文本：add_parser 子命令字面量集 + add_argument 旗标字面量集（正则提取，不 import 不 subprocess）；旗标按文件级字面量集合入集即可（⊆ 方向无需按子命令归属，循环内统一 add_argument 如 --project 以字面量入集）
- [x] 4.2 断言 04-cli.md「bin/ 辅助脚本」表 fenix_cli.py 行文档化子命令/旗标 ⊆ 注册面（断言面 MUST 限定该表格行：文档其余部分为 /fenix-* skill 与其他 bin/ 脚本条目，不在 fenix_cli.py 注册面内，全文比对必红）；失败消息列出未注册名 + 文档位置

## 5. 锚点族 D：冷却期数值承诺

- [x] 5.1 定位保障章节冷却期秒数文档化位置（键名锚点：cooldown_window_seconds / cooldown_threshold / cooldown_duration_seconds 等；主树现路径 docs/help/07-safeguards.md，P1 分组后为 guides/07-safeguards.md，键名定位免疫路径漂移），提取承诺数值
- [x] 5.2 定位代码侧冷却期常量（实现时定位，与 scripts/docs_lint.py 哨兵清单同源键），断言数值一致；映射登记进 docs-claims.md

## 6. 知识页与登记表（spec/knowledge/domains/docs-help/）

- [x] 6.1 新建 docs-claims.md：机制（文档为 fixture 代码为真相/D1）、四锚点登记表（锚点名/文档位置/代码位置/状态=active）、三元组纪律段（D4）、扩展棘轮步骤化纪律（D5）、分工判据（查存在找 lint、查语义找 claims，D6）；遵循 docs-help 域契约（元信息头/锚点真实/以代码为准）
- [x] 6.2 docs-lint.md 交叉引用段补 docs-claims 条目（互链：结构防线 ↔ 语义防线）；_domain.md 能力页表登记 docs-claims.md

## 7. 收尾自检

- [x] 7.1 `pytest tests/test_docs_claims.py` 全绿（零违规基线起步）；full-suite 无新增失败；flake 自检（无网络/时序/随机/import 副作用取证面，design D3 逐项核对）
- [x] 7.2 `python3 .fenix/bin/fenix_spec.py status --change docs-claims-tests` 全 artifact done；Deliverables 逐文件对账
