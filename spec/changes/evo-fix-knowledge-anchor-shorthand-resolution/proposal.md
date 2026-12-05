# 提案：知识体检锚点简写引用误报判据修正

## 背景与动机

知识体检的锚点检查（check_anchor_references，core/knowledge.py:813）对行内反引号简写 token 一律按项目仓库根（proot）解析：knowledge.py:902 is_file 失败即报「锚点悬空」，解析链没有插件目录相对回退。dsh-plugins 能力页 chat-polish-feature-toggles.md:52 的简写引用 tests/v0.2.2-baseline.css（实存于 fenix-dsh-chat-polish/tests/，仓库根下 tests/ 目录不存在）因此被误判悬空，自 2026-11-27 首报起四度产出、连续 3 天占待人工档一半名额，spec/knowledge/log.md 五日留痕修恒为 0。同函数已有「尾斜杠目录级引用放行」先例（knowledge.py:892，由在途件 evo-knowledge-audit-pending-consumption 任务 1.1 落地，落地后待人工 5→2），证明判定分支收窄的修法通路可行。

## 目标

1. check_anchor_references 对行内反引号简写 token 增加有界的插件目录相对解析回退：仓库根解析失败时逐一级子目录试 (proot/<dir>/path).is_file()，命中即放行，全不中才报悬空。
2. 真悬空（含同前缀但根与插件目录均不存在的引用）仍必须照报，不得因回退变体遮蔽。

## 非目标

- 不改锚点 token 正则与「悬空不进硬门、不机械自删」语义（2026-11-16-add-knowledge-anchor-lint-and-prune 已定）。
- 不做无条件「简写前缀放行」（会把仓库根下真悬空的同前缀引用一并遮蔽，见 design.md 权衡）。
- 不改体检提醒频次面（另有在途件管辖）。
- 划界：在途 evo-knowledge-audit-pending-consumption 非目标段明载简写形态「另立 SPEC」——本提案即该让渡部分。