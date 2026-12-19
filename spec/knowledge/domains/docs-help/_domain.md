# 帮助与文档
> 最后更新：2026-12-16 12:53 UTC+8

面向人类的框架使用文档体系：`docs/help/` 文档集的内容契约（读者分层：help 面向使用 Fenix 开发的用户，知识页面向维护者与 agent；五组分组 IA、全局唯一编号、手写语义 SVG 图表、元信息头、重叠内容单源、写作契约与贯穿示例项目）、Dashboard 帮助中心功能（含语义 SVG 内联、小节目录折叠/站内搜索/上下篇/导航双语体验面）、帮助文档机械检查器（六项，含可读性与读者身份）与 llms.txt agent 通道、文档行为承诺的可执行断言（docs-claims：文档为 fixture 代码为真相源的语义防线），以及「治理与保障」篇（保障机制与调度治理规则同篇两节）。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [help-docs-entry-skill](help-docs-entry-skill.md) | 帮助文档撰写入口 `/fenix-docs` skill（开工必读顺序、交付清单、网站同步顺序；背景与取舍归 ADR-409） | 2026-12-18 09:22 |
| [help-docs](help-docs.md) | 帮助文档集（docs/help/ 内容契约：读者分层与写作契约、五组分组、语义 SVG 图表、贯穿示例项目） | 2026-12-16 12:53 |
| [help-docs-contra-behavior-fix](help-docs-contra-behavior-fix.md) | 帮助文档反偏差纪律（断言与代码一致） | 2026-10-04 04:57 |
| [help-docs-mechanism-coverage](help-docs-mechanism-coverage.md) | 帮助文档机制覆盖面契约（覆盖判据/落位/篇幅/读者分层两段式与按章覆盖现状） | 2026-12-16 12:53 |
| [help-center](help-center.md) | Dashboard 帮助中心（文档/图片伺服 API、语义 SVG 内联渲染与词表、小节 TOC 折叠/站内搜索/上下篇/导航双语、markdown 含图片渲染、连续截图图库归并（相邻独立截图并排 2–4 张缩略卡，网站同构）、搜索框+本页目录按钮落标题栏 filters 槽位、文档目录 sticky 钉住、移动端目录抽屉） | 2026-12-19 23:30 |
| [help-doc-registry-guard](help-doc-registry-guard.md) | HELP_DOC_ORDER 注册守卫（docs/help 递归全集与阅读动线清单双向机械一致，漏登/幽灵登记即构建失败） | 2026-12-03 11:25 |
| [docs-safeguards-chapter](docs-safeguards-chapter.md) | 治理与保障文档篇（保障机制 + 调度治理规则同篇两节） | 2026-12-03 11:25 |
| [docs-lint](docs-lint.md) | 帮助文档机械检查器（六项检查：链接/锚点 slug 双端同源/图片/哨兵双写/知识页符号/可读性与读者身份 R1–R5；零违规基线与哨兵伴随维护口径；llms.txt --check 同门接入） | 2026-12-16 12:53 |
| [docs-map](docs-map.md) | 能力面→帮助文档映射表（起草时查表填 docs-impact 声明块；纯参考、lint 不消费、映射质量归评审门） | 2026-12-16 12:53 |
| [help-llms-txt](help-llms-txt.md) | llms.txt agent 可读文档索引（静态产物、简介单源 README、生成 + --check 双模式、覆盖断言随 full-suite 门） | 2026-12-03 14:54 |
| [docs-claims](docs-claims.md) | 文档行为承诺的可执行断言（docs-claims 模式：文档为 fixture 代码为真相源；四锚点族登记表、失败三元组契约、扩展棘轮；与 docs-lint 分工：查存在找 lint、查语义找 claims） | 2026-12-03 23:44 |
| [help-docs-improvement-baseline](help-docs-improvement-baseline.md) | 帮助文档改进基线（缺口清单与改进主线，含语言/图表/页型三类落地折叠） | 2026-12-16 12:53 |
