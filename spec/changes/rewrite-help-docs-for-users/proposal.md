## Why

2026-12-16 对标 BMAD 文档站（`docs.bmad-method.org/start/how-bmad-works/` 及其源码）发现 `docs/help/` 三个系统性差距（证据与截图见 [对标分析报告](../../../docs/plans/2026-12-16-bmad-docs-gap-analysis.md)）：

1. **读者身份漂移**：docs-help 域名义「面向人类」，实际写给维护代码的 agent——内部标识符密度 13.3/千字（对标 2.7）、RFC-2119 规范语言 11 处、内部 SPEC slug 53 处、源码行号与日志原文入文；`install.md` 自认「目标读者：负责部署的 agent」。根因是知识页（维护者视角）内容平移进 help 时没有翻译步骤，且既有「机制覆盖面契约」要求 help「每处附 file:line 代码锚点」。
2. **图表全是 Mermaid 自动布局**：无排版层级、CJK 裁切、靠不可见边凑网格的「可视化表格」；BMAD 用手写语义 SVG（只有类名无颜色）+ 构建期内联 + CSS token 设计系统，一张图服务明暗主题。
3. **缺整类页型**：选路线、真实教程、场景页、为什么页、Agent 深度页、推送之后、成本预算、获取帮助——BMAD 全有，fenix 一篇没有；无贯穿示例项目。

用户定调：**help 写给使用 Fenix 框架进行开发的用户，`spec/knowledge` 写给框架维护者和 agent。** 12-02 对标报告已补齐的 IA / 守卫 / llms.txt / 四新章不在本次范围。

## What Changes

五个工作流，分五阶段交付，每阶段边界可独立验证：

- **契约与工具**：读者身份分层写入知识页；`scripts/docs_lint.py` 新增第⑥项「可读性与读者身份」检查（规范语言 / 源码行号 / 内部 SPEC slug / 私有符号 / 源码模块路径，reference 与 install.md 对后两类豁免）；帮助中心 `img` 组件对 `diagrams/*.svg` 内联渲染（DOMParser 净化、失败回退 `<img>`）+ `help.css` 的 `.fenix-diagram` 词表（颜色经 antd CSS 变量、字号 14/12/11 落宪法阶）；侧栏新增「场景」分组；`HELP_DOC_ORDER` 重排阅读动线。**BREAKING**（契约层）：知识页「图表一律 mermaid」与「help 每处附代码锚点」两条既有纪律被取代。
- **结构**：新增 `docs/help/scenarios/` 组（6 篇）与 `docs/help/diagrams/`（5 张 SVG）；`install.md` 拆出 5 分钟快速安装为新篇。现有文件名与两位编号一律不改（用户裁决：保护 docs-claims 锚点与外部链接），新页用全局唯一编号 22–35。
- **重写**：`README.md` 重写为「选路线」入口；`02-concepts.md` 重写为「Fenix 如何工作」枢纽页；`03-lifecycle.md`、`07-governance-safeguards.md`、`install.md` 用户视角重写（用户可感知机制与数值口径全部保留，实现史 / 内部符号 / slug / 行号 / 日志原文下沉知识页）；其余 17 篇轻改至写作契约零违规（`CHANGELOG.md` 仅做变更登记）。
- **新页 12 篇**：入门 4（快速安装 / 第一个真实 SPEC / 为什么这样设计 / 认识 Agent）+ 场景 6（小改动 / 从对话出发 / 原型转产品 / 存量代码库接入 / 三条路线走查 / 推送之后）+ 成本与预算 + 获取帮助。
- **图表**：5 张手写语义 SVG（闭环四步、状态机、Agent 拓扑、full vs fast-track、验证三步），Markdown 以散文 alt 引用；时序图继续 Mermaid。全站引入贯穿示例项目「团队书签墙」。

**非目标**：团队采用指南、多人协作场景页、完整 i18n、Ask AI 组件、文档平台迁移、重新编号、14 类 Agent 各一页（合并为一篇分组卡片页）。

## Capabilities

### New Capabilities

（无——本次全部为既有能力的 delta。）

### Modified Capabilities

- `help-docs`：分组结构扩为五组（新增 `scenarios/`）并登记 12 篇新页与 `diagrams/` 目录；「图表一律使用 mermaid」被 REMOVED，由「示意图承载形态与设计系统」取代（五类门面图手写语义 SVG + 散文 alt，时序图保留 mermaid）；ADDED「读者身份与写作契约」「贯穿示例项目约定」「README 作为选路线入口」「新增入门与场景页型」「既有文档用户视角重写」。
- `help-center`：MODIFIED「帮助页布局与渲染」——整块补全（上一轮 MODIFIED 丢失了分组列表与 mermaid 条款），侧栏分组增「场景」，阅读动线重排；ADDED「语义 SVG 图内联渲染」。
- `help-docs-lint`：ADDED「可读性与读者身份检查」——第⑥项五条规则 + 豁免目录 + 零违规基线 + fixture 用例。
- `help-docs-mechanism-coverage`：ADDED「机制描述读者分层」——help 中的机制描述采用用户视角两段式，源码锚点 / 私有符号 / slug / 实现史归知识页，help 链接指向；数值口径纪律不变。

## Impact

**文档面**：`docs/help/` 全部 23 篇既有文档被修订或重写；新增 12 篇 `.md`、5 张 `.svg`；`llms.txt` 重新生成；根 `README.md` 的安装入口改指快速安装篇。

**代码面**：`core/dashboard/static/src/pages/help/index.tsx`（`HELP_DOC_GROUPS` 增 scenarios；`img` 组件 SVG 内联）、`help.css`（`.fenix-diagram` 词表）、`core/dashboard/static/src/locales/zh-CN.ts` + `en-US.ts`（`help.index.group.scenarios`）、`core/dashboard/server.py`（`HELP_DOC_ORDER`）、`scripts/docs_lint.py`（第⑥项）、`scripts/gen_llms_txt.py`（确认 `scenarios/` 处理）。

**测试面**：`tests/test_docs_lint.py`（⑥ 用例）、`tests/test_dashboard_help_api.py`（`diagrams/*.svg` 经图片端点 200 `image/svg+xml`）、`core/dashboard/static/tests/helpDiagramInline.test.mjs`（新建：路径判定纯函数 + CSS 词表落阶 / 零硬编码色）。必须保持全绿的既有门：`tests/test_docs_claims.py`（A1–A4 / B1–B2 / C1 / D1–D2 锚点）、`tests/test_help_doc_registry.py`、`core/dashboard/static/tests/mermaidFontSize.test.mjs`。

**知识面**：`spec/knowledge/domains/docs-help/` 下 7 页同步（`_domain.md`、`help-docs`、`help-center`、`docs-lint`、`help-docs-mechanism-coverage`、`docs-map`、`help-docs-improvement-baseline`）；从 help 下沉的实现细节核对对应业务域能力页已有承接，缺失者补入。

**风险**：主树现有 16 个 `agents/*.md` 未提交改动（非本 SPEC 产生）在派发时会被 autostash，本 SPEC 不触碰这些文件，合回冲突概率低；帮助中心站内搜索索引从 23 篇增至 35 篇（约 300 KB），仍在既有内存索引设计容量内。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/README.md
  - docs/help/CHANGELOG.md
  - docs/help/install.md
  - docs/help/getting-started/01-quick-start.md
  - docs/help/getting-started/02-concepts.md
  - docs/help/getting-started/03-lifecycle.md
  - docs/help/guides/05-verification.md
  - docs/help/guides/07-governance-safeguards.md
  - docs/help/guides/08-dashboard.md
  - docs/help/guides/16-prototype-annotation.md
  - docs/help/guides/17-safety-privacy.md
  - docs/help/guides/20-best-practices.md
  - docs/help/guides/21-playgroup-workstation.md
  - docs/help/reference/04-cli.md
  - docs/help/reference/09-config.md
  - docs/help/reference/10-artifacts.md
  - docs/help/reference/11-logs.md
  - docs/help/reference/14-knowledge-atlas.md
  - docs/help/reference/18-api-reference.md
  - docs/help/runbooks/12-faq.md
  - docs/help/runbooks/13-self-update.md
  - docs/help/runbooks/15-dsh-harness-runbook.md
  - docs/help/runbooks/19-upgrade-migration.md
knowledge_pages:
  - spec/knowledge/domains/docs-help/_domain.md
  - spec/knowledge/domains/docs-help/help-docs.md
  - spec/knowledge/domains/docs-help/help-center.md
  - spec/knowledge/domains/docs-help/docs-lint.md
  - spec/knowledge/domains/docs-help/help-docs-mechanism-coverage.md
  - spec/knowledge/domains/docs-help/docs-map.md
  - spec/knowledge/domains/docs-help/help-docs-improvement-baseline.md
no_impact: null
```
