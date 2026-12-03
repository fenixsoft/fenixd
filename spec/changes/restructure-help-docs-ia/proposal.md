## Why

docs/help/ 已从 11 篇增长到 16 篇正文，另有 942 行部署手册（docs/install.md）游离在帮助文档集之外。平铺编号结构出现四类结构性问题（审计依据：docs/plans/2026-12-02-help-docs-improvement-benchmark.md §1/§3-P1）：

1. **导航压力**：16 篇平铺编号无分组，README 靠一段软叙述导览，读者无法按任务（学会/操作/查阅/排障）定位章节；
2. **双写漂移**：06-governance.md:275 与 07-safeguards.md:140 对告警冷却期双写（两处数值口径已构成漂移温床）；02-concepts 的 Provider 隔离节与 09-config.md:146,177 对键名与路径三写；
3. **深浅失衡**：09-config.md 单篇混杂速查/全键/合并规则（:301 附近多主题段落），14-knowledge-atlas.md 仅 74 行——知识真相源作为核心子系统篇幅过薄；
4. **边界模糊**：10-artifacts 与 11-logs 的分工无开头互列，读者需通读两篇才能分清。

P0（fix-help-center-delivery，依赖前置）承载交付止损与注册守卫（spec 已落、实现随依赖链先行流转），本 SPEC MUST 在 P0 归档后进入实现；本篇承接结构重组（用户指令明确的 P1 档位）。

## What Changes

- **IA 分组重组**：16 篇正文迁入 `getting-started/`、`guides/`、`reference/`、`runbooks/` 四组（一律 git mv 保历史），两位编号保留为组内序号、文件名不改；docs/install.md 收编为 docs/help/install.md（根级附录）；README.md 重写为分组导览。
- **双写收敛**：06/07 合并为「治理与保障」单篇两节（guides/07-governance-safeguards.md，07 为载体、06 删除）；02 Provider 隔离节收缩为概念描述+指向 09 的链接，键名与路径仅在 09 单源；10↔11 开头互列「本篇管什么/不管什么」。
- **深浅再平衡**：09-config 按「常用键速查→全键参考→合并规则」拆节 + :301 附近多主题段落拆分；14-knowledge-atlas 扩写到与 13/15 同级篇幅。
- **元信息头**：每篇正文与 install.md 头部加「最后更新 ｜ 适用版本」行（CI 提醒机制归 P2，本篇只落静态行）。
- **帮助中心路径适配**：文档 API 与前端支持组内相对路径（清单含 group 字段、侧栏按组分节、相对链接与 img src 以当前文档目录为基解析）。
- **注册守卫升级**：HELP_DOC_ORDER 改相对路径清单，守卫升级为递归 `**/*.md` 全集断言。
- **知识页同步**：docs-help 域知识页的结构契约与路径规则同步更新。

## Capabilities

### New Capabilities

（无——本篇全部为既有能力的规格演进）

### Modified Capabilities
- `help-docs`: 结构契约升级——废弃平铺编号「11 篇」契约（与现实脱节），新增分组结构、元信息头、重叠内容单源三项要求（既有规格：spec/archive/2026-09-10-add-dashboard-help-center/specs/help-docs/）
- `help-center`: 文档读取 API 与前端渲染支持子目录相对路径、侧栏分组、img/链接按当前文档目录锚定（既有规格：spec/archive/2026-09-10-add-dashboard-help-center/specs/help-center/）
- `help-doc-registry-guard`: 守卫升级为递归全集与组内路径清单（本依赖链 P0 引入：spec/changes/fix-help-center-delivery/specs/help-doc-registry-guard/）

## Impact

- `docs/help/**` 全目录（16 篇迁移 + 内容修订 + README 重写）、`docs/install.md`（迁出至 docs/help/install.md）
- `core/dashboard/server.py`（HELP_DOC_ORDER 相对路径化 + 登记 install.md；HELP_DOC_NAME_RE 核对子目录语义）
- `core/dashboard/routes/help_routes.py`（清单端点返回相对路径与 group；排序动线保持）
- `core/dashboard/static/src/pages/help/index.tsx`（分组侧栏、相对链接与 img 锚定改当前文档目录）
- `tests/test_dashboard_help_api.py`、`tests/test_help_doc_registry.py`（路径形态适配）
- `spec/knowledge/domains/docs-help/`（help-docs.md、help-center.md、_domain.md）
- `README.md`（仓库根，install.md 链接改指 docs/help/install.md）
- 前端构建产物 dist/ 由 frontend-build 门覆盖（reference）
