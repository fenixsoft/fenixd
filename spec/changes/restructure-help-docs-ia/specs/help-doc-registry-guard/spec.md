## MODIFIED Requirements

### Requirement: HELP_DOC_ORDER 注册守卫
系统 SHALL 提供机械守卫测试，断言 docs/help/ **递归全集**（`**/*.md`，排除 images/ 目录）与 core/dashboard/server.py 的 HELP_DOC_ORDER 清单（组内相对路径形态）强一致（双向：无未登记文档、无幽灵登记条目），根级 README.md 与 install.md MUST 在清单中登记。守卫 MUST 并入 pytest 测试套件（随 full-suite 质量门运行），使「新增帮助文档不登记 HELP_DOC_ORDER」成为必然失败的构建。

排序兜底（core/dashboard/routes/help_routes.py 未登记者排序追加）作为显示层容错保留；一致性由本守卫机械断言保证，不依赖兜底。

#### Scenario: 全部登记时通过
- **WHEN** docs/help/**/*.md 递归集合（排除 images/）与 HELP_DOC_ORDER 相对路径集合相等（含 README.md、install.md 与全部组内文档）
- **THEN** 守卫测试通过

#### Scenario: 未登记文档即失败
- **WHEN** docs/help/ 任一组内新增新文档而 HELP_DOC_ORDER 未登记
- **THEN** 守卫测试失败，失败信息列出未登记相对路径

#### Scenario: 幽灵登记即失败
- **WHEN** HELP_DOC_ORDER 登记了 docs/help/ 下（递归）不存在的相对路径
- **THEN** 守卫测试失败，失败信息列出幽灵条目
