# HELP_DOC_ORDER 注册守卫

<!-- knowledge: capability=help-doc-registry-guard rev=2
     sources=spec/changes/fix-help-center-delivery,spec/changes/restructure-help-docs-ia -->

docs/help/ 文档递归全集与帮助中心阅读动线清单 HELP_DOC_ORDER 的机械一致性守卫：新增帮助文档不登记清单必然导致测试失败，堵住「文档落盘却被阅读动线漏登、只能靠排序兜底显形」的复发通道。

## 规则

- 双向强一致断言：docs/help/ 递归全集（`**/*.md`，排除 `images/` 目录）与 `core/dashboard/server.py` 的 HELP_DOC_ORDER 清单（组内相对路径形态，如 `guides/07-governance-safeguards.md`）集合必须相等——无未登记文档（漏登即失败，失败信息列出未登记相对路径）、无幽灵登记（清单登记磁盘不存在的相对路径即失败，列出条目）、无重复登记条目。
- 英文覆盖层 `docs/help/en/` 不计入递归全集、不登记 `HELP_DOC_ORDER`（bilingual-help-docs：清单只登记基础路径，前端按语言取 `en/` 前缀内容），配对由 docs_lint 第⑧项守卫。
- 根级锚：`README.md`（目录索引）与 `CHANGELOG.md`（附录）显式在清单断言中（附录须压尾），作为索引与附录两条动线起止点的防回退锚；`docs/install.md` 为机器可读部署手册，不在 `docs/help/` 下、不入清单。
- 分组动线序断言：HELP_DOC_ORDER 排序按「README → getting-started → guides → reference → runbooks → 附录（CHANGELOG.md 压尾）」单调有序，动线乱序即失败。
- 守卫并入 pytest 测试套件随 full-suite 质量门运行：新增帮助文档不登记 HELP_DOC_ORDER 是必然失败的构建，「靠排序兜底静默通过」不可达。
- 显示层排序兜底（help_routes 清单端点对未登记者字典序追加）保留为容错：未登记文档在帮助中心仍可见（显示可用性优先，不把显示层缺口升级为 500 故障）；清单一致性由本守卫机械保证，不依赖兜底。
- 守卫收集口径与文档清单端点（`/api/help/docs` 递归收集）保持一致；文档集结构调整（组目录增删）时两者同批演进。

## 代码锚点

- 守卫测试：`tests/test_help_doc_registry.py`
- 阅读动线清单单源：`core/dashboard/server.py`（HELP_DOC_ORDER、HELP_DOC_NAME_RE）
- 排序兜底容错：`core/dashboard/routes/help_routes.py`

## 溯源

- 2026-12-03 fix-help-center-delivery（spec/changes/fix-help-center-delivery/） — 新建本能力：HELP_DOC_ORDER 补登 16-prototype-annotation.md 后建立双向机械守卫（漏登/幽灵登记/重复条目即失败），排序兜底保留为显示层容错
- 2026-12-03 restructure-help-docs-ia（spec/changes/restructure-help-docs-ia/） — 守卫升级为递归全集断言（`**/*.md` 排除 images/、组内相对路径清单、README/install 根级显式锚、分组动线序断言），平铺一层根目录口径退役
