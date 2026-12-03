## ADDED Requirements

### Requirement: HELP_DOC_ORDER 注册守卫
系统 SHALL 提供机械守卫测试，断言 docs/help/ 根目录实际 `.md` 文档全集与 core/dashboard/server.py:83-100 的 HELP_DOC_ORDER 清单强一致（双向：无未登记文档、无幽灵登记条目），并断言 16-prototype-annotation.md 已在清单中。守卫 MUST 并入 pytest 测试套件（随 full-suite 质量门运行），使「新增帮助文档不登记 HELP_DOC_ORDER」成为必然失败的构建。

排序兜底（core/dashboard/routes/help_routes.py:105-106 未登记者字典序追加）作为显示层容错保留；一致性由本守卫机械断言保证，不依赖兜底。

#### Scenario: 全部登记时通过
- **WHEN** docs/help/*.md 实际集合与 HELP_DOC_ORDER 集合相等（含 16-prototype-annotation.md）
- **THEN** 守卫测试通过

#### Scenario: 未登记文档即失败
- **WHEN** docs/help/ 新增 17-foo.md 而 HELP_DOC_ORDER 未登记
- **THEN** 守卫测试失败，失败信息列出未登记文件名

#### Scenario: 幽灵登记即失败
- **WHEN** HELP_DOC_ORDER 登记 docs/help/ 下不存在的文件名
- **THEN** 守卫测试失败，失败信息列出幽灵条目
