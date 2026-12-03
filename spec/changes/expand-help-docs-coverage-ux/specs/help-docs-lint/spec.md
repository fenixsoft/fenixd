# Spec Delta: help-docs-lint

## ADDED Requirements

### Requirement: 帮助文档机械检查器

`scripts/docs_lint.py` SHALL 对 `docs/help/` 全目录执行以下检查，任一失败以非零退出码结束并逐条输出违规（文件路径 + 行号 + 违规描述）：

1. **相对链接解析**：所有 `.md` 文件内指向 `.md` 的相对链接（含 `../` 前缀）MUST 解析到真实存在的文件；
2. **锚点解析**：链接中的 `#锚点` 片段 MUST 能在目标文档的标题 slug 中找到（slug 算法 MUST 与帮助中心前端渲染的 heading id 一致）；
3. **图片在场**：所有 `![...](相对路径)` 引用的图片文件 MUST 存在于 `docs/help/` 目录树内；
4. **哨兵值双写检测**：检查器维护哨兵值清单（数值口径 + 描述），任一哨兵值在 `docs/help/` 正文中命中多于 1 个文件时 MUST 告警（列出全部命中位置）；
5. **知识页↔代码一致性**：`spec/knowledge/domains/docs-help/` 知识页中引用的代码锚点（`file.py` + 符号名形态）MUST 在代码树中能检索到同名文件与符号（不校验行号漂移，只校验存在性）。

#### Scenario: 全部检查通过
- **WHEN** 在文档与代码一致的主树上运行 `python3 scripts/docs_lint.py`
- **THEN** 退出码为 0 且无违规输出

#### Scenario: 断链被捕获
- **WHEN** 任一帮助文档包含指向不存在文件的相对链接后运行检查器
- **THEN** 退出码非 0 且输出含该文件路径、行号与目标路径的违规行

#### Scenario: 哨兵值双写被捕获
- **WHEN** 哨兵清单中的数值口径（如告警冷却期秒数）出现在两个及以上文件后运行检查器
- **THEN** 退出码非 0 且输出列出全部命中文件与行号

### Requirement: 文档检查接入测试链

`tests/test_docs_lint.py` MUST 以 pytest 用例形式调用 `scripts/docs_lint.py` 的检查入口，使全部检查随 pytest full-suite 门执行；用例失败输出 MUST 包含与独立运行一致的违规明细。

#### Scenario: full-suite 门拦截文档劣化
- **WHEN** 开发者提交引入断链的帮助文档改动并运行 `pytest tests/test_docs_lint.py`
- **THEN** 用例失败且失败信息逐条列出违规
