# 提案：知识体检行内简写锚点误报修复

## 背景

知识体检锚点存活检查（core/knowledge.py check_anchor_references，归档 SPEC 2026-11-16-add-knowledge-anchor-lint-and-prune 交付；目录级尾斜杠放行已由在途 SPEC evo-knowledge-audit-pending-consumption 任务 1.1 修补，落地提交 34e1467c0 2026-11-27）仍有一类误报未消：行内反引号简写 token 只按仓库根解析。dsh-plugins 能力页 chat-polish-feature-toggles.md:59 行内引用 tests/v0.2.2-baseline.css（实存于插件目录 fenix-dsh-chat-polish/tests/ 下），被误判「锚点悬空」：2026-11-27 首报起连续 3 天进待人工档（体检留痕 spec/knowledge/log.md 11-27/11-28/11-29 三日连报），11-28 audit 又将该已知误报转写 .fenix/todo.md 顶层（提交 31166b0），人工每次消费待人工档都需重复核查同一条。

判据现状：悬空判定行 core/knowledge.py:947 (proot / path).is_file() 只按仓库根解析（34e1467c0 落地时为 :902，其后文件移位）；:904-913 注释处行内 code span 被刻意保留为真实引用（对齐 _scan_pages 行级口径），插件目录相对简写无任何回退解析。11-24 既有条目已登记同函数根因，判据零修复 5 天。只读运行 check_anchor_references('/root/dsh-plugins') 返回 2 条发现，其中本条即本误报（另一条 deepseek-ai/dsh-client-ui-sidebar 属下方非目标声明的跨仓引用形态）；该 token 反查一级子目录仅 fenix-dsh-chat-polish/tests/v0.2.2-baseline.css 一处命中，误报与回退放行可行性 100% 实证。目录级同型误报的修复已验证「判据修正→次日体检收敛」通路（待人工 5→2，34e1467c0 11-27 落地、11-28 体检生效）。

## 目标

1. 行内简写回退解析：根解析失败的锚点 token 依次按 <仓库根>/<一级子目录>/<path> 回退探测，恰好一个一级子目录命中实存文件时放行不再报悬空，消除插件目录相对简写误报。
2. 精度保持：零命中或多重命中仍报悬空；按仓库根可直达的 token 与目录级尾斜杠放行分支行为不变。

## 非目标

- 不改 validate_knowledge 硬门（维持归档件 D2「锚点检查不进硬门、防全树折叠阻塞」设计）。
- 不为多重命中引入白名单或歧义消解机制：命中歧义仍按悬空报告待人工裁决。
- 不处理跨仓引用与概念词形 token 两类误报形态（在途 SPEC 已声明为其接受的可见噪声）。
- 待人工档另一项 dsh-plugin-rollout.md 实为 marker sources 逗号后带空格不可解析（非「缺失」，_MARKER_FIELD_RE 截断防御宁报不漏），属知识页内容一行修复、在 dsh-plugins 仓完成，不设本 SPEC 任务。