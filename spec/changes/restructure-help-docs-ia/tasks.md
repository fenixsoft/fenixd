## Deliverables

```yaml
# 结构迁移（git mv 而来：新路径对本仓库为新建文件，内容同步修订）
- path: docs/help/getting-started/01-quick-start.md
  kind: new
- path: docs/help/getting-started/02-concepts.md
  kind: new
- path: docs/help/getting-started/03-lifecycle.md
  kind: new
- path: docs/help/guides/05-verification.md
  kind: new
- path: docs/help/guides/07-governance-safeguards.md
  kind: new
- path: docs/help/guides/08-dashboard.md
  kind: new
- path: docs/help/guides/16-prototype-annotation.md
  kind: new
- path: docs/help/reference/04-cli.md
  kind: new
- path: docs/help/reference/09-config.md
  kind: new
- path: docs/help/reference/10-artifacts.md
  kind: new
- path: docs/help/reference/11-logs.md
  kind: new
- path: docs/help/reference/14-knowledge-atlas.md
  kind: new
- path: docs/help/runbooks/12-faq.md
  kind: new
- path: docs/help/runbooks/13-self-update.md
  kind: new
- path: docs/help/runbooks/15-dsh-harness-runbook.md
  kind: new
- path: docs/help/install.md
  kind: new
# 旧路径删除（迁移后不存在）
- path: docs/help/01-quick-start.md
  kind: delete
- path: docs/help/02-concepts.md
  kind: delete
- path: docs/help/03-lifecycle.md
  kind: delete
- path: docs/help/04-cli.md
  kind: delete
- path: docs/help/05-verification.md
  kind: delete
- path: docs/help/06-governance.md
  kind: delete
- path: docs/help/07-safeguards.md
  kind: delete
- path: docs/help/08-dashboard.md
  kind: delete
- path: docs/help/09-config.md
  kind: delete
- path: docs/help/10-artifacts.md
  kind: delete
- path: docs/help/11-logs.md
  kind: delete
- path: docs/help/12-faq.md
  kind: delete
- path: docs/help/13-self-update.md
  kind: delete
- path: docs/help/14-knowledge-atlas.md
  kind: delete
- path: docs/help/15-dsh-harness-runbook.md
  kind: delete
- path: docs/help/16-prototype-annotation.md
  kind: delete
- path: docs/install.md
  kind: delete
# 原地修改
- path: docs/help/README.md
  kind: modify
- path: core/dashboard/server.py
  kind: modify
- path: core/dashboard/routes/help_routes.py
  kind: modify
- path: core/dashboard/static/src/pages/help/index.tsx
  kind: modify
- path: core/dashboard/static/dist/index.html
  kind: reference
- path: tests/test_dashboard_help_api.py
  kind: modify
- path: tests/test_help_doc_registry.py
  kind: new
- path: spec/knowledge/domains/docs-help/help-docs.md
  kind: modify
- path: spec/knowledge/domains/docs-help/help-center.md
  kind: modify
- path: spec/knowledge/domains/docs-help/_domain.md
  kind: modify
- path: README.md
  kind: modify
```

## 1. 阶段一：结构迁移（先迁移后适配）

- [ ] 1.1 按 design D1 映射表建立四组目录并 git mv 迁移 16 篇正文（编号文件名不改）；`git mv docs/install.md docs/help/install.md`（根级附录）；images/ 保持根级不动；06-governance.md 本阶段暂随迁移入 guides/（内容合并见 3.1，先不删除以免阶段一守卫误报）
- [ ] 1.2 全部文档（含 README 与 install.md）交叉链接与 #锚点修订：以当前文档所在目录为基改写相对路径（跨组 `../`、组内直连、根级 `../README.md`），完成后全仓 grep 16 个旧平铺文件名与 `docs/install.md` 旧路径零命中（覆盖面：docs/help、spec/knowledge、README.md、skills/、core/ 内文档指引 prose 除外——后者按 design D4 不改）

## 2. 阶段二：帮助中心路径适配

- [ ] 2.1 core/dashboard/server.py：HELP_DOC_ORDER 改组内相对路径清单（含 README.md 与 install.md 登记，动线顺序保持阅读逻辑：README→getting-started→guides→reference→runbooks→附录）；HELP_DOC_NAME_RE 维持 `^[A-Za-z0-9._/-]+\.md$` 并核对 resolve 归属校验对子目录路径生效（`..` 片段仍 400）
- [ ] 2.2 core/dashboard/routes/help_routes.py：清单端点每项返回相对路径 name + 一级标题 title + group（路径首段，根级为空字符串）；排序动线不变、未登记兜底保留；tests/test_help_doc_registry.py 守卫升级为递归 `**/*.md`（排除 images/）与 HELP_DOC_ORDER 双向强一致断言
- [ ] 2.3 前端 core/dashboard/static/src/pages/help/index.tsx：侧栏按组分节渲染（组标题：入门/指南/参考/运维手册/附录，group 空值归附录区顶部索引位）；`?doc=` 参数与页内导航改相对路径；文档内相对链接与 img src 以当前文档所在目录为基解析（移除 P0 留下的「锚定根目录」假设注释）
- [ ] 2.4 tests/test_dashboard_help_api.py 用例适配：组内文档读取（合法 200、`..` 穿越 400、不存在 404）、清单含 group 字段且动线排序、根级 README/install 可达

## 3. 阶段三：双写收敛与内容修订

- [ ] 3.1 06/07 合并（以 07 为载体，design D3）：将 guides/06-governance.md 的内容吸收为 guides/07-governance-safeguards.md 的「调度治理规则」节（预算/重试/告警分级/冷却期/熔断数值口径），与既有「保障机制」节构成同篇两节；冷却期数值单源（06:275 与 07:140 双写点消灭）；随后 `git rm docs/help/guides/06-governance.md` 并全仓 grep 零命中
- [ ] 3.2 02-concepts Provider 隔离节收缩为概念描述+指向 `../reference/09-config.md` 的链接；Provider 配置键名与目录路径仅在 09 出现（02 与 09:146,:177 三写点 grep 复核消灭）
- [ ] 3.3 reference/10-artifacts.md 与 reference/11-logs.md 开头互列「本篇管什么/不管什么」边界块并互相指向
- [ ] 3.4 reference/09-config.md 拆节重排：常用键速查→全键参考→合并规则三节；:301 附近多主题段落按单主题拆分为新增小节（遵守纪律：新标题新增、既有标题文本不改，防 `#锚点` 断裂）
- [ ] 3.5 reference/14-knowledge-atlas.md 扩写至 ≥150 行（与 13/15 同级）：知识页 schema 与目录组织、`_inbox` 回填管线、体检车道行为、index-first 消费纪律、与帮助文档集的两态关系（同一能力清单、面向读者不同）
- [ ] 3.6 修正 guides/16-prototype-annotation.md 图片引用为 `../images/…`（images/ 保持根级）；13 号指向 install.md 的链接改 `../install.md` 同集直链

## 4. 元信息头与 README 重写

- [ ] 4.1 每篇正文（16 篇）与 install.md 主标题后加元信息行 `> 最后更新：2026-12-03 ｜ 适用版本：≥ v<仓库根版本文件实况>`（版本号以仓库根版本定义为准，逐篇一致）
- [ ] 4.2 docs/help/README.md 重写：分组目录表（四组+附录，组题：入门/指南/参考/运维手册/附录）+「新用户入门」「运维排查」两条 persona 阅读路径 + 保留 P0 修正后的「以代码为准」句（09 链接改组内路径）

## 5. 知识页同步

- [ ] 5.1 spec/knowledge/domains/docs-help/help-docs.md：:10 结构契约行改分组 IA 描述（四组+根级 README/install、编号为组内序号）+ 增补元信息头与单源收敛契约；help-center.md：路径规则改组内相对路径、清单含 group、侧栏分组渲染描述；_domain.md 索引涉及结构描述处一并核对

## 6. 收尾自检

- [ ] 6.1 `pytest tests/test_help_doc_registry.py tests/test_dashboard_help_api.py` 通过；前端 `pnpm build`（core/dashboard/static/）通过（dist 为 reference 不提交）；全量 pytest 无新增失败
- [ ] 6.2 Deliverables 对账：新路径 16+1 全部存在、旧路径 17 全部不存在、原地修改文件均已变更；旧文件名与 docs/install.md 旧路径全仓 grep 零命中；全部相对链接与 #锚点解析有效
