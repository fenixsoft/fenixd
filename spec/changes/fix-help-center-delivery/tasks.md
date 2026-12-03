## Deliverables

```yaml
- path: core/dashboard/server.py
  kind: modify
- path: core/dashboard/routes/help_routes.py
  kind: modify
- path: core/dashboard/static/src/pages/help/index.tsx
  kind: modify
- path: core/dashboard/static/dist/index.html
  kind: reference
- path: docs/help/13-self-update.md
  kind: modify
- path: docs/help/README.md
  kind: modify
- path: docs/help/09-config.md
  kind: modify
- path: .fenix/config.template.yaml
  kind: modify
- path: README.md
  kind: modify
- path: tests/test_dashboard_help_api.py
  kind: modify
- path: tests/test_help_doc_registry.py
  kind: new
- path: spec/knowledge/domains/docs-help/help-center.md
  kind: modify
```

## 1. 帮助中心图片服务

- [x] 1.1 后端新增 `GET /api/help/image?name=<相对路径>` 端点（core/dashboard/routes/help_routes.py，口径对齐 `_api_help_doc` :110-155）：文件名白名单 `^[A-Za-z0-9._/-]+\.(png|jpg|jpeg|gif|webp|svg)$`（常量与 MIME 映射表放 core/dashboard/server.py:80 HELP_DOC_NAME_RE 旁）+ `resolve().is_relative_to(HELP_DOCS_DIR)` 双保险 + 扩展名→MIME 映射（png/jpg/jpeg/gif/webp/svg）+ 白名单/穿越 400、不存在 404、读失败 500
- [x] 1.2 core/dashboard/server.py:83-100 HELP_DOC_ORDER 补登 `16-prototype-annotation.md`（置于 15-dsh-harness-runbook.md 之前，符合阅读动线：批注与页面调试属日常使用章节）
- [x] 1.3 前端 markdown 渲染新增 img 组件（core/dashboard/static/src/pages/help/index.tsx）：http(s) 外链原样输出；相对路径 src 锚定 docs/help 根转 `/api/help/image?name=<src>`；留注释声明「锚定根目录假设，P1 分组后需改为锚定当前文档所在目录」
- [x] 1.4 图片端点用例并入 tests/test_dashboard_help_api.py（沿用既有 HELP_DOCS_DIR monkeypatch 设施 :41-81）：合法 200+MIME、白名单外 400、`../` 穿越 400、不存在 404、读失败 500（泛化文案，见 specs/help-center/spec.md 读失败约定）。穿越用例 MUST 同时覆盖两道防线：「匹配白名单正则、仅 resolve 归属校验拦截」形态（如 `name=../images/x.png`）与被扩展名白名单直接拒绝形态（如 `secret.py`、`../README.md`）

## 2. 注册守卫

- [x] 2.1 新增 tests/test_help_doc_registry.py：解析 HELP_DOC_ORDER（import core.dashboard.server 后读清单，避免字符串解析漂移）与 docs/help/ 根目录实际 `*.md` 集合做双向强一致断言——未登记失败并列文件名、幽灵登记失败并列条目、含 16-prototype-annotation.md 断言；注释声明「P1 分组后升级为递归 **/*.md + 组内路径清单」

## 3. 断链治理

- [x] 3.1 docs/help/13-self-update.md:5,:220 两条 `../install.md` 改为指向 README.md 的相对链接（保留原句语义），文字注明完整部署手册位于仓库 docs/install.md（942 行，install.md 收编由后续 P1 承载）；完成后全目录扫描确认 `](../` 相对链接零命中

## 4. 过时点清零

- [x] 4.1 .fenix/config.template.yaml 按 docs/help/09-config.md:586-599 漂移表核对修正**注释**：impl_run_budget 注释缺省 4→6（`DEFAULT_IMPL_RUN_BUDGET = 6`）、max_turns 400→300（`_clamped_max_turns` 读点口径）、daily_run_limit 300→50；shutdown_drain_seconds: 0 保留值、注释明确「代码缺省 1800，此处 0 为 fenix-init 新项目开箱快速停机的有意配置」；顶层 timeout_supervision 注释明确「仅回退开关，canonical 位置为 agents.timeout_supervision」。不修改任何运行时值
- [x] 4.2 docs/help/09-config.md:586-599 漂移表收口：已修正注释的三行（impl_run_budget/max_turns/daily_run_limit）移除，token_budget_millions 一致行（模板值=代码缺省、无差异语义）一并移除，保留 shutdown_drain_seconds 与 timeout_supervision 两行键语义说明，章节引言改为「模板注释已与代码缺省对齐，差异仅为有意保留的开箱语义」；遵守反偏差纪律：修正单元=表格行/句子替换，不改小节标题（防 `#模板值与代码缺省不一致` 锚点断裂，docs/help/README.md:29 引用该锚点）
- [x] 4.3 docs/help/README.md:29 注记更新：移除「README.md 与 config.template.yaml 存在若干过时描述」，改为「.fenix/config.template.yaml 注释已与代码缺省对齐，实际生效值以项目 .fenix/config.yaml 为准（未配置键按代码缺省）」；保留「以代码为准」原则句与 09 锚点引用
- [x] 4.4 根 README.md 过时断言复核：全文检索涉及安装步骤、配置键名、缺省值的句段与代码实况比对，不符处按反偏差纪律修正（修正单元=句子/表格行替换，数值以代码锚点为准）

## 5. 知识页同步

- [x] 5.1 spec/knowledge/domains/docs-help/help-center.md 同步：API 清单新增图片端点条目（`GET /api/help/image?name=` 白名单+MIME+归属校验，与 :15 路径防护行并列）；修正 :12 「其余按文件名字典序」为「按 HELP_DOC_ORDER 阅读动线排序（core/dashboard/server.py:83-100），未登记者排序兜底字典序追加且被注册守卫测试（tests/test_help_doc_registry.py）证明不可达」

## 6. 收尾自检

- [x] 6.1 运行 `pytest tests/test_help_doc_registry.py tests/test_dashboard_help_api.py` 通过；前端 `pnpm build`（core/dashboard/static/）通过，dist 产物为构建门职责不提交（reference）
- [x] 6.2 对照 Deliverables 段逐文件确认在实现分支存在且已修改（reference 除外），docs/help/ 内 `](../` 与 `images/` 引用扫描零越界、图片端点可达
