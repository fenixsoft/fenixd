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
- path: spec/knowledge/domains/docs-help/docs-safeguards-chapter.md
  kind: modify
- path: README.md
  kind: modify
```

## 1. 阶段一：结构迁移与后端机械适配（同批交付，保证全量测试绿）

- [x] 1.1 按 design D1 映射表建立四组目录并 git mv 迁移 16 篇正文（编号文件名不改）；`git mv docs/install.md docs/help/install.md`（根级附录）；images/ 保持根级不动；06-governance.md 本阶段暂随迁移入 guides/06-governance.md（内容合并见 3.1，先不删除以免治理数值在合并前丢失；阶段一以组内路径将其暂登记进 HELP_DOC_ORDER，阶段三合并后删除并摘除登记）
- [x] 1.2 全部文档（含 README 与 install.md）交叉链接与 #锚点修订：以当前文档所在目录为基改写相对路径（跨组 `../`、组内直连、根级 `../README.md`），完成后全仓 grep 16 个旧平铺文件名与 `docs/install.md` 旧路径零命中（覆盖面：docs/help、spec/knowledge、README.md、skills/、core/ 内文档指引 prose 除外——后者按 design D4 不改）

- [x] 1.3 core/dashboard/server.py：HELP_DOC_ORDER 改组内相对路径清单（含 README.md 与 install.md 登记，动线顺序保持阅读逻辑：README→getting-started→guides→reference→runbooks→附录；guides/06-governance.md 为阶段一临时登记项，阶段三合并后摘除）；HELP_DOC_NAME_RE 升级为 `^[A-Za-z0-9._/-]+\.md$`（现状 `^[A-Za-z0-9._-]+\.md$` 不含 `/`，本项为升级非维持）并核对 resolve 归属校验对子目录路径生效（`..` 片段仍 400）
- [x] 1.4 core/dashboard/routes/help_routes.py：清单端点每项返回相对路径 name + 一级标题 title + group（路径首段，根级为空字符串）；排序动线不变、未登记兜底保留；清单来源从 iterdir 平铺扫盘改为覆盖组内子目录（递归或按 ORDER 展开）
- [x] 1.5 tests/test_help_doc_registry.py 新建守卫：递归 `**/*.md`（排除 images/）与 HELP_DOC_ORDER 双向强一致断言；tests/test_dashboard_help_api.py 用例适配：组内文档读取（合法 200、`..` 穿越 400、不存在 404）、清单含 group 字段且动线排序、根级 README/install 可达
- [x] 1.6 阶段一收尾：`pytest tests/test_help_doc_registry.py tests/test_dashboard_help_api.py` 通过（文档迁移与后端适配必须同批交付——迁移后清单端点平铺扫盘与既有 API 用例必然失败，纯文档提交会被 full-suite 质量门拦截）

## 2. 阶段二：前端适配

- [x] 2.1 前端 core/dashboard/static/src/pages/help/index.tsx：侧栏按组分节渲染（组标题：入门/指南/参考/运维手册/附录，group 空值归附录区顶部索引位）；`?doc=` 参数与页内导航改相对路径；文档内相对链接与 img src 以当前文档所在目录为基解析（核对现行以 docs/help/ 根为基的锚定行为并改为当前文档目录锚定）

## 3. 阶段三：双写收敛与内容修订

- [x] 3.1 06/07 合并（以 07 为载体，design D3）：将 guides/06-governance.md 的内容吸收为 guides/07-governance-safeguards.md 的「调度治理规则」节（预算/重试/告警分级/冷却期/熔断数值口径），与既有「保障机制」节构成同篇两节；冷却期数值单源（06:275 与 07:140 双写点消灭）；随后 `git rm docs/help/guides/06-governance.md` 并从 HELP_DOC_ORDER 摘除其临时登记项（守卫双向断言强制对齐），全仓 grep 零命中
- [x] 3.2 02-concepts Provider 隔离节收缩为概念描述+指向 `../reference/09-config.md` 的链接；Provider 配置键名与目录路径仅在 09 出现（02 与 09:146,:177 三写点 grep 复核消灭）
- [x] 3.3 reference/10-artifacts.md 与 reference/11-logs.md 开头互列「本篇管什么/不管什么」边界块并互相指向
- [x] 3.4 reference/09-config.md 拆节重排：常用键速查→全键参考→合并规则三节；:301 附近多主题段落按单主题拆分为新增小节（遵守纪律：新标题新增、既有标题文本不改，防 `#锚点` 断裂）
- [x] 3.5 reference/14-knowledge-atlas.md 扩写至 ≥150 行（与 13/15 同级）：知识页 schema 与目录组织、`_inbox` 回填管线、体检车道行为、index-first 消费纪律、与帮助文档集的两态关系（同一能力清单、面向读者不同）
- [x] 3.6 修正 guides/16-prototype-annotation.md 图片引用为 `../images/…`（images/ 保持根级）；13 号指向 install.md 的链接改 `../install.md` 同集直链

## 4. 元信息头与 README 重写

- [x] 4.1 每篇正文（16 篇）与 install.md 主标题后加元信息行 `> 最后更新：2026-12-03 ｜ 适用版本：≥ v<仓库根版本文件实况>`（版本号以仓库根版本定义为准，逐篇一致）
- [x] 4.2 docs/help/README.md 重写：分组目录表（四组+附录，组题：入门/指南/参考/运维手册/附录）+「新用户入门」「运维排查」两条 persona 阅读路径 + 保留 P0 修正后的「以代码为准」句（09 链接改组内路径）

## 5. 知识页同步

- [x] 5.1 spec/knowledge/domains/docs-help/help-docs.md：:10 结构契约行改分组 IA 描述（四组+根级 README/install、编号为组内序号）+ 增补元信息头与单源收敛契约 + 修订「保障机制专章的契约由 docs-safeguards-chapter 能力页承载」句（06/07 合并后保障机制不再是独立专章）；docs-safeguards-chapter.md：整页结构定位改写（07-safeguards.md 已迁 guides/ 并与 06 合并为 07-governance-safeguards.md，06 章不再存在）；help-center.md：路径规则改组内相对路径、清单含 group、侧栏分组渲染描述；_domain.md 索引涉及结构描述处一并核对

## 6. 收尾自检

- [x] 6.1 `pytest tests/test_help_doc_registry.py tests/test_dashboard_help_api.py` 通过；前端 `pnpm build`（core/dashboard/static/）通过（dist 为 reference 不提交）；全量 pytest 无新增失败
- [x] 6.2 Deliverables 对账：新路径 16 项全部存在（15 篇正文新路径 + install.md；06 无新路径，内容并入 07 载体）、旧路径 17 全部不存在、原地修改文件均已变更；旧文件名与 docs/install.md 旧路径全仓 grep 零命中；全部相对链接与 #锚点解析有效

## 验证修复（原地打回第 1 轮）

- [x] 先复核失败有效性：逐条核对 `spec/changes/restructure-help-docs-ia/verification-report.md` 中失败场景的期望断言（状态字面量/选择器/前置数据）与产品实际行为是否相符——断言与产品不符属场景缺陷，修场景文件；确属产品行为不符才修产品代码（复核结论：stale-paths/cooldown 断言有效属真实产品残留须修产品；config-restructure/live-read 属场景缺陷已被 judge 原地修复，产品无改动义务）
- [x] 按复核结论修复：场景缺陷改场景文件，真实产品 Bug 改产品代码（BUG-01：spec/knowledge 三页+server.py 注释+core/ 八文件平铺引用清零+node_modules .tmp 测试遗留 bundle 清除；BUG-02：FAQ:57 冷却期默认值改链接指向合并篇；另按折叠契约更新 help-docs-improvement-baseline 页三缺口落地态）
- [x] 修复后重跑验证确认通过（场景文件原命令探针：stale-paths/cooldown/config-sections 三场景 exit 0；定向回归 134 passed；前端 586 测试+构建通过；live-read 依赖 serving 实例由验证链重跑，场景文件已为 judge 修复版）
- 派单失败指纹（受理比对基线）：cli-stale-paths-zero-hit=49d66efe0b20、cli-cooldown-single-source=34af630efc58、cli-config-restructure-sections=0b9301d26016、cli-live-read-no-rebuild=b6e62c6e3ce7
- 修复申报探针义务（judge-repair-claim-gate）：product 修复申报前MUST 对被修场景做最小真机探针（针对修复后产物——重建/重载后实例或构建，不得对未加载修复的旧实例取证），并按 .fenix-run-result.json `verification.repair_probe` 字段（scenario_id/fingerprint/matches_dispatch）附探针签名与上述派单指纹的一致性标注；探针复现派单指纹不得申报成功（受理指纹门将拒收）
