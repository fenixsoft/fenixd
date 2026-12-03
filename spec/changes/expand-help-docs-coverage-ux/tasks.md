## Deliverables

```yaml
# 新章与记录
- path: docs/help/guides/17-safety-privacy.md
  kind: new
- path: docs/help/reference/18-api-reference.md
  kind: new
- path: docs/help/runbooks/19-upgrade-migration.md
  kind: new
- path: docs/help/guides/20-best-practices.md
  kind: new
- path: docs/help/CHANGELOG.md
  kind: new
- path: docs/help/llms.txt
  kind: new
# 既有文档修订（登记、互链、散点吸收；P1 未合并前主树无分组路径，声明 kind: new——实现分支内由前置 SPEC 先行提供）
- path: docs/help/README.md
  kind: modify
- path: docs/help/install.md
  kind: new
- path: docs/help/runbooks/12-faq.md
  kind: new
- path: docs/help/runbooks/13-self-update.md
  kind: new
- path: docs/help/guides/07-governance-safeguards.md
  kind: new
- path: docs/help/reference/04-cli.md
  kind: new
- path: docs/help/getting-started/02-concepts.md
  kind: new
- path: docs/help/reference/14-knowledge-atlas.md
  kind: new
# 帮助中心体验（前端 + 端点）
- path: core/dashboard/routes/help_routes.py
  kind: modify
- path: core/dashboard/server.py
  kind: modify  # HELP_DOC_ORDER 定义处（server.py:83），任务 2.1 登记新章必改
- path: core/dashboard/static/src/pages/help/index.tsx
  kind: modify
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: core/dashboard/static/dist/index.html
  kind: reference
# 机械检查器与 LLM 通道
- path: scripts/docs_lint.py
  kind: new
- path: scripts/gen_llms_txt.py
  kind: new
- path: tests/test_docs_lint.py
  kind: new
- path: tests/test_dashboard_help_api.py
  kind: modify
# 运行时产物
- path: .fenix/help_feedback.jsonl
  kind: reference
# 知识页同步
- path: spec/knowledge/domains/docs-help/help-center.md
  kind: modify
- path: spec/knowledge/domains/docs-help/help-docs.md
  kind: modify
- path: spec/knowledge/domains/docs-help/docs-lint.md
  kind: new
- path: spec/knowledge/domains/docs-help/_domain.md
  kind: modify
```

## 1. 四新章撰写与互链

- [x] 1.1 guides/17-safety-privacy.md：按 spec 覆盖要求成篇（防自批与治理闭环保障面/数据落盘位置与敏感面/外部模型调用数据边界/运行用户与权限假设，全部以代码实况为准），至少与 guides/07-governance-safeguards.md 互链，遵循 help-docs 既有契约（元信息头、以代码为准、mermaid 按需）
- [x] 1.2 reference/18-api-reference.md：逐个盘点 core/dashboard/routes/ 路由注册产出全量端点清单表（路径/方法/参数/响应码），与 04-cli.md 互链区分「HTTP API vs 命令行」边界
- [x] 1.3 runbooks/19-upgrade-migration.md：升级步骤与回退/数据与配置迁移/破坏性变更应对；吸收 docs/help/install.md §12 与 12-faq、13-self-update 中升级迁移散点成篇，原位各加一行指向 19 的互链（install.md 本体不移动）
- [x] 1.4 guides/20-best-practices.md：SPEC 粒度与拆分/验收标准写法/知识回填纪律/常见反模式，结论取材既有文档（02/14/07 等）并互链，不重复展开原文细节
- [x] 1.5 既有篇互链落点修订：07（→17）、04（→18）、02（→20）、14（→20）、README 目录表登记四章与 CHANGELOG（各自分组行内）

## 2. 登记与 changelog

- [x] 2.1 HELP_DOC_ORDER 登记 4 新章（动线位：17 随 guides、18 随 reference、19 随 runbooks、20 随 guides 尾）与 CHANGELOG.md（根级附录位，install.md 之后）；核对注册守卫测试仍双向一致
- [x] 2.2 docs/help/CHANGELOG.md 建立一行式条目（日期+一句话+影响篇目，最新在上），首条记录本次 P0-P2 三步改造总览

## 3. 帮助中心体验

- [x] 3.1 前端 TOC：pages/help/index.tsx 阅读区实现标题提取（h2/h3，utils 单一模块生成 slug）+ 小节目录渲染 + 点击平滑滚动 + 滚动高亮联动
- [x] 3.2 前端搜索：进入帮助中心拉全部正文构建内存倒排（中文 bigram + 英文 \w+ 切词），头部搜索框返回文档+小节+摘录结果并可点击直达；零后端端点
- [x] 3.3 上下篇导航：阅读区底部按 HELP_DOC_ORDER 渲染相邻篇链接（首篇无上一篇、末篇无下一篇）
- [x] 3.4 反馈端点：core/dashboard/routes/help_routes.py 新增 POST /api/help/feedback（doc 须在清单内、verdict ∈ {useful,useless}、comment 可选 ≤500 字符；追加写 .fenix/help_feedback.jsonl；400/500 分支）；tests/test_dashboard_help_api.py 补正/反用例
- [x] 3.5 反馈组件：阅读区底部有用/没用+可选文字入口，接 3.4 端点，成功/失败态呈现
- [x] 3.6 双语词条：locales/zh-CN.ts 新增 help.* 域键（组标题/搜索/上一篇下一篇/反馈/目录），en-US.ts enOverrides 补英文；未覆盖词回退中文
- [x] 3.7 前端 pnpm build 通过（dist 为 reference）；帮助页五项体验人工冒烟（TOC 跳转高亮/中英文搜索/上下篇/反馈落盘/英文界面）

## 4. docs lint 检查器

- [x] 4.1 scripts/docs_lint.py：五项检查器（相对链接解析/#锚点 slug 解析/图片在场/哨兵值双写 grep/知识页↔代码符号存在性）+ 违规输出（文件+行号+描述）+ 非零退出；slug 算法按 design D6 与前端 utils 对齐；哨兵首版清单按 design D4
- [x] 4.2 tests/test_docs_lint.py：包装检查入口为 pytest 用例（随 full-suite 门），失败输出与独立运行一致；构造断链/双写/覆盖缺失的 tmp 用例验证检查器自身有效
- [x] 4.3 对当前 docs/help 全库跑 lint 至零违规（作为 D6 slug 基线）；发现的历史问题随本任务修复

## 5. llms.txt 通道

- [x] 5.1 scripts/gen_llms_txt.py：生成模式（解析 README 分组目录表取简介，产出全集索引；README 自身等表外条目用内置固定简介兜底）+ --check 模式（差异非零退出）
- [x] 5.2 生成 docs/help/llms.txt 入库；覆盖断言用例并入 tests/test_docs_lint.py（索引集合与文档全集双向一致，排除 images/、CHANGELOG.md、llms.txt 自身）

## 6. 知识页同步

- [x] 6.1 docs-lint.md 新知识页：五项检查器机制与口径、哨兵清单维护规则（新数值口径入哨兵为文档任务伴随动作）、slug 算法约定与零违规基线纪律、lint 与 llms --check 的接入点（pytest full-suite）
- [x] 6.2 help-center.md 扩写五项体验机制（TOC/搜索/反馈端点/上下篇/双语词条域）并修正与实现漂移处；help-docs.md 补四章覆盖与 CHANGELOG、llms.txt 通道契约；_domain.md 索引登记 docs-lint.md

## 7. 收尾自检

- [x] 7.1 pytest tests/test_docs_lint.py tests/test_dashboard_help_api.py 通过；全量 pytest 无新增失败；docs lint 与 llms --check 双零违规
- [x] 7.2 Deliverables 对账：新文件全在盘、llms.txt 覆盖=全集、四新章互链与登记核对、知识页四文件变更齐

## 验证修复（原地打回第 1 轮）

- [x] 先复核失败有效性：逐条核对 `spec/changes/expand-help-docs-coverage-ux/verification-report.md` 中失败场景的期望断言（状态字面量/选择器/前置数据）与产品实际行为是否相符——断言与产品不符属场景缺陷，修场景文件；确属产品行为不符才修产品代码（复核结论：docs-api-reference-matches-routes 属真实文档缺陷——修复前探针逐字复现派单签名 exit 1 + 9 端点缺失清单，文档 0 提及/代码全在场；help-toc-render-jump-highlight 属 flaky 非缺陷——场景选择器与 index.tsx:689 逐字一致、同实例重试 34ms 即过，已列入豁免清单，不改产品不改场景）
- [x] 按复核结论修复：场景缺陷改场景文件，真实产品 Bug 改产品代码（修复 18-api-reference.md：补 command-center×6 新「指挥中心」节、run-cancel、spec-freeze/spec-unfreeze 专行（spec-freeze 原仅被子串巧合覆盖）、修正「其他」节 SSE 错记——/api/stream 才是 SSE 端点、/api/events 为 JSON 轮询且已有专行）
- [x] 修复后重跑验证确认通过（修复后同款探针 API-REF-COVERED 93 exit 0；docs lint 0 违规；llms.txt --check 一致；tests/test_docs_lint.py + test_dashboard_help_api.py + test_help_doc_registry.py 50 passed）
- 派单失败指纹（受理比对基线）：docs-api-reference-matches-routes=5418ffc6f641、help-toc-render-jump-highlight=31c958051783
- 修复申报探针义务（judge-repair-claim-gate）：product 修复申报前MUST 对被修场景做最小真机探针（针对修复后产物——重建/重载后实例或构建，不得对未加载修复的旧实例取证），并按 .fenix-run-result.json `verification.repair_probe` 字段（scenario_id/fingerprint/matches_dispatch）附探针签名与上述派单指纹的一致性标注；探针复现派单指纹不得申报成功（受理指纹门将拒收）
