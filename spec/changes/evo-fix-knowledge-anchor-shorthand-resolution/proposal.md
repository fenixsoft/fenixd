# 提案：知识体检锚点简写引用误报判据修正

## 背景与动机

知识体检的锚点检查（check_anchor_references，core/knowledge.py:858）对行内反引号简写 token 一律按项目仓库根（proot）解析：knowledge.py:947 的 `not (proot / path).is_file()` 失败即报「锚点悬空」，解析链没有插件目录相对回退。dsh-plugins 能力页 chat-polish-feature-toggles.md:52 的简写引用 tests/v0.2.2-baseline.css（实存于 fenix-dsh-chat-polish/tests/，仓库根下 tests/ 目录不存在）因此被误判悬空，自 2026-11-27 首报起四度产出、连续 3 天占待人工档一半名额，spec/knowledge/log.md 五日留痕修恒为 0。同函数已有「尾斜杠目录级引用放行」先例（knowledge.py:937，已由 evo-knowledge-audit-pending-consumption 任务 1.1 落地，提交 34e1467c0，落地后待人工 5→2），证明判定分支收窄的修法通路可行。

实测佐证：只读运行 `check_anchor_references('/root/dsh-plugins')` 返回 2 条发现——`tests/v0.2.2-baseline.css` 为误报（文件实存于唯一一级子目录 fenix-dsh-chat-polish/tests/），`deepseek-ai/dsh-client-ui-sidebar` 为真悬空（仓库根与全部一级子目录均无此路径），后者可作精度回归锚点。

行号注记：文中行号随实现漂移，定位以函数名与分支表达式为准。

## 目标

1. check_anchor_references 对行内反引号简写 token 增加有界的插件目录相对解析回退：仓库根解析失败时逐个一级子目录试 (proot/<dir>/path).is_file()，**恰好一个**一级子目录命中实存文件时放行；零命中维持悬空报。
2. 精度保持（防遮蔽）：零命中或**多重命中**（两个及以上一级子目录存在同名相对路径，引用有歧义）仍必须照报「锚点悬空」，交人工裁决；根解析可直达的 token 与目录级尾斜杠放行分支行为不变。回退候选一级子目录 MUST 排除 `_ANCHOR_SKIP_PREFIXES` 覆盖的目录（如 node_modules），与既有豁免口径对齐。

## 非目标

- 不改锚点 token 正则与「悬空不进硬门、不机械自删」语义（2026-11-16-add-knowledge-anchor-lint-and-prune 已定）。
- 不做无条件「简写前缀放行」（会把仓库根下真悬空的同前缀引用一并遮蔽，见 design.md 权衡）。
- 不为多重命中引入白名单或歧义消解机制：多重命中仍按悬空报告待人工裁决。
- 不改体检提醒频次面（另有在途件管辖）。
- 划界：在途 evo-knowledge-audit-pending-consumption 非目标段明载简写形态「另立 SPEC」——本提案即该让渡部分。该「另立」位置已存在 2026-11-29 草稿 `evo-knowledge-anchor-inline-shorthand-resolution`（目标与交付物重合、未进入实现）：本 SPEC 为唯一执行件（语义取本件「唯一命中放行」），落地后该草稿按重复件关闭，MUST NOT 并行派发两件。
