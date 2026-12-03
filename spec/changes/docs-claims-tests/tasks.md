## Deliverables

```yaml
- path: tests/test_docs_claims.py
  kind: new
- path: spec/knowledge/domains/docs-help/docs-claims.md
  kind: new
- path: spec/knowledge/domains/docs-help/_domain.md
  kind: modify
- path: spec/knowledge/domains/docs-help/docs-lint.md
  kind: new  # 由前置 SPEC expand-help-docs-coverage-ux 在实现分支先行提供（P2 尚未合并，主树暂无此文件），本 SPEC 在其上补交叉引用段
```

## 1. 测试基建（tests/test_docs_claims.py）

- [ ] 1.1 解析工具函数：markdown 表格按键名取行（`表格行定位(文本, 键名) -> 行文本 | None`）、清单项提取；解析失败与断言失败两类异常/消息形态可区分（design D2/D4）
- [ ] 1.2 失败三元组 helper：`(doc_pos, code_anchor, fix_hint) -> 消息文本` 统一格式，供全部锚点族复用

## 2. 锚点族 A：配置缺省一致性

- [ ] 2.1 解析 docs/help/09-config.md 漂移表（按配置键名定位行），提取代码缺省列数值
- [ ] 2.2 四键断言：impl_run_budget ↔ core/pm_engine/budget.py:34（6）、max_turns ↔ runner.py:9817（300）、daily_run_limit ↔ runner.py:9578（50）、shutdown_drain_seconds ↔ 代码缺省（1800，实现时定位常量定义处并在测试注释登记）
- [ ] 2.3 解析失败场景自测（表格缺行/缺列→解析失败消息类）

## 3. 锚点族 B：阅读动线排序

- [ ] 3.1 定位帮助 README 动线承诺段（P1 交付后的分组结构版，实现时按 README 实际措辞选结构锚点），提取文档化动线顺序
- [ ] 3.2 排序断言：HELP_DOC_ORDER 清单序 + 未登记字典序追加（优先 import help_routes 排序真实现；不可 import 时测试内语义复刻 + 注释登记同步义务；禁 HTTP 层取证）
- [ ] 3.3 未登记文档兜底行为断言（order.get(name, len(order)) 语义）

## 4. 锚点族 C：CLI 注册面

- [ ] 4.1 静态扫描 bin/fenix_cli.py 源码文本：add_parser 子命令集 + 各子命令 add_argument 旗标集（正则提取，不 import 不 subprocess）
- [ ] 4.2 断言 04-cli.md 文档化子命令/旗标 ⊆ 注册面；失败消息列出未注册名 + 文档位置

## 5. 锚点族 D：冷却期数值承诺

- [ ] 5.1 定位保障章节（guides/07-governance-safeguards.md）冷却期秒数文档化位置（键名锚点），提取承诺数值
- [ ] 5.2 定位代码侧冷却期常量（实现时定位，与 scripts/docs_lint.py 哨兵清单同源键），断言数值一致；映射登记进 docs-claims.md

## 6. 知识页与登记表（spec/knowledge/domains/docs-help/）

- [ ] 6.1 新建 docs-claims.md：机制（文档为 fixture 代码为真相/D1）、四锚点登记表（锚点名/文档位置/代码位置/状态=active）、三元组纪律段（D4）、扩展棘轮步骤化纪律（D5）、分工判据（查存在找 lint、查语义找 claims，D6）；遵循 docs-help 域契约（元信息头/锚点真实/以代码为准）
- [ ] 6.2 docs-lint.md 交叉引用段补 docs-claims 条目（互链：结构防线 ↔ 语义防线）；_domain.md 能力页表登记 docs-claims.md

## 7. 收尾自检

- [ ] 7.1 `pytest tests/test_docs_claims.py` 全绿（零违规基线起步）；full-suite 无新增失败；flake 自检（无网络/时序/随机/import 副作用取证面，design D3 逐项核对）
- [ ] 7.2 `python3 .fenix/bin/fenix_spec.py status --change docs-claims-tests` 全 artifact done；Deliverables 逐文件对账
