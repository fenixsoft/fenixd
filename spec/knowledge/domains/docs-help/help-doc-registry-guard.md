# HELP_DOC_ORDER 注册守卫

<!-- knowledge: capability=help-doc-registry-guard rev=1
     sources=spec/changes/fix-help-center-delivery -->

docs/help/ 文档全集与帮助中心阅读动线清单 HELP_DOC_ORDER 的机械一致性守卫：新增帮助文档不登记清单必然导致测试失败，堵住「文档落盘却被阅读动线漏登、只能靠排序兜底显形」的复发通道。

## 规则

- 双向强一致断言：docs/help/ 根目录实际 `.md` 文档全集（与文档清单端点同一收集口径）与 `core/dashboard/server.py` 的 HELP_DOC_ORDER 清单集合必须相等——无未登记文档（漏登即失败，失败信息列出文件名）、无幽灵登记（清单登记磁盘不存在的文件名即失败，列出条目）、无重复登记条目。
- 守卫并入 pytest 测试套件随 full-suite 质量门运行：新增帮助文档不登记 HELP_DOC_ORDER 是必然失败的构建，「靠排序兜底静默通过」不可达。
- 显示层排序兜底（未登记者字典序追加进文档清单）保留为容错：未登记文档在帮助中心仍可见（显示可用性优先，不把显示层缺口升级为 500 故障）；清单一致性由本守卫机械保证，不依赖兜底。
- `16-prototype-annotation.md` 显式在清单断言且排序位于 `15-dsh-harness-runbook.md` 之前，作为阅读动线补登的防回退锚。
- 守卫按平铺根目录一层 `*.md` 断言；帮助文档集重组分组入子目录时，守卫必须同步升级为递归 `**/*.md` + 组内路径清单断言，与文档清单端点的收集口径保持一致。

## 代码锚点

- 守卫测试：`tests/test_help_doc_registry.py`
- 阅读动线清单单源：`core/dashboard/server.py`（HELP_DOC_ORDER）
- 排序兜底容错：`core/dashboard/routes/help_routes.py`

## 溯源

- 2026-12-03 fix-help-center-delivery（spec/changes/fix-help-center-delivery/） — 新建本能力：HELP_DOC_ORDER 补登 16-prototype-annotation.md 后建立双向机械守卫（漏登/幽灵登记/重复条目即失败），排序兜底保留为显示层容错
