## Why

帮助中心存在用户实际可见的交付破损（审计依据：docs/plans/2026-12-02-help-docs-improvement-benchmark.md §1/§6）：

1. **6 张截图全部裂图**：docs/help/16-prototype-annotation.md:22,28,34,38,106,121 引用 images/16-*.png，但后端文档白名单仅允许 `.md`（core/dashboard/server.py:80 `HELP_DOC_NAME_RE`）、无图片读取端点，前端 markdown 渲染也不处理 img——图片在磁盘上存在（docs/help/images/ 6 个文件）却不可达。
2. **两条越界断链**：docs/help/13-self-update.md:5,:220 引用 `../install.md`，跳出 docs/help/ 目录，违反自家「相对链接目标必须存在于 docs/help/」契约。
3. **阅读动线漏登且无守卫**：HELP_DOC_ORDER 硬编码 16 项清单（core/dashboard/server.py:83-100）漏登 16-prototype-annotation.md，靠排序兜底（core/dashboard/routes/help_routes.py:105-106 `order.get(d["name"], len(order))`）才未被帮助中心丢弃；下次新增文档必然重演，且现状无机械检查能发现。
4. **自认过时未清零**：docs/help/README.md:29 注记「README.md 与 config.template.yaml 存在若干过时描述」；漂移点已逐项澄清于 docs/help/09-config.md:586-599，但源头 `.fenix/config.template.yaml` 的误导注释未修。

此四项均属 P0 止损：用户可见破损 + 缺陷会自我复制（漏登）+ 自曝家丑（过时注记）。

## What Changes

- **帮助中心图片服务**：后端新增图片读取端点（扩展名白名单 + resolve 归属校验，口径与文档端点 `_api_help_doc` 同构）+ 前端 markdown img 渲染（相对 src 锚定 docs/help 根转端点 URL）→ 修复 16 号 6 张裂图。
- **补登阅读动线**：HELP_DOC_ORDER 补登 16-prototype-annotation.md。
- **注册守卫（新能力）**：新增机械一致性测试，断言 docs/help/ 实际文档全集与 HELP_DOC_ORDER 强一致（双向），未登记/幽灵登记即失败。
- **断链治理**：13 号两条 `../install.md` 改为 docs/help 内可达形态（install.md 收编与站内直链由后续 P1 承载）。
- **过时点清零**：修 `.fenix/config.template.yaml` 误导注释对齐代码缺省（不改运行时值）、收口 docs/help/09-config.md:586-599 漂移表与 docs/help/README.md:29 注记、复核根 README.md 过时句段。

## Capabilities

### New Capabilities
- `help-doc-registry-guard`: docs/help 文档全集与 HELP_DOC_ORDER 清单的机械一致性守卫（测试套件内断言，未登记即失败）

### Modified Capabilities
- `help-center`: 帮助中心文档 API 新增图片读取端点；帮助页 markdown 渲染新增图片支持（能力既有规格位于 spec/archive/2026-09-10-add-dashboard-help-center/specs/help-center/）

## Impact

- `core/dashboard/server.py` — HELP_DOC_NAME_RE 旁新增图片白名单常量与 MIME 映射；HELP_DOC_ORDER 补登 16 号
- `core/dashboard/routes/help_routes.py` — 新增 GET /api/help/image 端点
- `core/dashboard/static/src/pages/help/index.tsx` — markdown 渲染新增 img 组件
- `docs/help/13-self-update.md`、`docs/help/README.md`、`docs/help/09-config.md` — 断链修复、注记与漂移表收口
- `.fenix/config.template.yaml` — 注释对齐代码缺省（git 已入库文件）
- `README.md`（仓库根）— 过时句段复核修正
- `tests/test_dashboard_help_api.py` — 图片端点用例；`tests/test_help_doc_registry.py`（新）— 注册守卫用例
- 前端构建产物 dist/ 由 frontend-build 质量门覆盖，不作为 git 交付物
