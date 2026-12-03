# Spec Delta: help-docs

## ADDED Requirements

### Requirement: 新增四类覆盖章节

帮助文档集 MUST 新增以下四章，落位与全局编号如下（衔接 P1 分组结构，全局编号 17-20 无组内冲突）：

| 文件 | 组 | 主题 | 内容要求 |
| --- | --- | --- | --- |
| `guides/17-safety-privacy.md` | guides | 安全与隐私 | 防自批与治理闭环的保障面、数据落盘位置与敏感面、外部模型调用的数据边界、运行用户与权限假设 |
| `reference/18-api-reference.md` | reference | API 参考 | Dashboard 全量 HTTP API 清单（路径/方法/参数/响应码），与 `core/dashboard/routes/` 实现一一对应 |
| `runbooks/19-upgrade-migration.md` | runbooks | 升级与迁移 | 版本升级步骤与回退、数据与配置迁移、破坏性变更应对，吸收 install.md §12 与 12-faq、13-self-update 中升级迁移散点后互链 |
| `guides/20-best-practices.md` | guides | 最佳实践 | SPEC 粒度与拆分、验收标准写法、知识回填纪律、常见反模式，取材既有文档结论并互链 |

四新章 MUST：遵循 help-docs 能力既有全部契约（以代码为准、相对链接有效、锚点真实、mermaid 按需）；在正文中与既有相关篇目互链（17↔07、18↔04、19↔install.md 与 12-faq、13-self-update、20↔02 与 14）；登记进 HELP_DOC_ORDER 与 README 分组目录表。

#### Scenario: 新章在场且互链
- **WHEN** 检查 docs/help 目录树
- **THEN** 四个新章文件存在于上表路径，且每章至少含指向对应既有篇目的链接

#### Scenario: API 参考与实现一致
- **WHEN** 逐条比对 `reference/18-api-reference.md` 的端点清单与 `core/dashboard/routes/` 路由注册
- **THEN** 每个注册路由在文档中有条目，文档条目路径与实现一致

### Requirement: 重大变更记录

`docs/help/CHANGELOG.md` MUST 存在，采用「日期 + 一句话变更 + 影响篇目」的一行式条目格式（最新在上），记录影响帮助文档读者行为或口径的重大变更；README 目录表 MUST 提示 CHANGELOG 的存在与用途。

#### Scenario: changelog 在场且可追溯
- **WHEN** 检查 docs/help/CHANGELOG.md
- **THEN** 文件存在、条目按日期倒序、每条含影响篇目
