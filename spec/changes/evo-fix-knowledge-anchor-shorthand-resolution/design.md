# 设计：锚点简写引用解析回退

## 改动点（单仓：Fenix Harness）

1. core/knowledge.py check_anchor_references 判定链（当前 :937-:950 区域；行号以函数与分支表达式为准，随实现漂移）：在 `elif not (proot / path).is_file():` 悬空分支前插入有界回退——sorted 遍历 proot.iterdir() 的一级子目录，收集 `d.is_dir() and (d / path).is_file()` 且 `d` 不属于 `_ANCHOR_SKIP_PREFIXES` 覆盖目录（如 node_modules）的命中子目录列表；恰好 1 个命中即放行（continue），0 个或 2 个及以上命中走原悬空报。行号形态分支与目录级尾斜杠放行分支位于回退之前，判定不变。
2. tests/test_knowledge_anchor_check.py：扩展既有目录放行用例组——补「唯一插件目录命中不报」「两个一级子目录同名命中仍报」「仓库根与全部插件目录均不存在仍报」「仓库根可直达 token 不受回退影响」「node_modules 等豁免目录命中不计入」用例；既有目录级放行三例（实存尾斜杠目录不报、缺失目录仍报、文件级与行号不回归）不回归。

## 权衡

- 解析式回退 vs 前缀放行：前缀放行（凡 tests/ 开头即放）会把真悬空同前缀引用一并静默，弃用。
- 唯一命中放行 vs 任意命中放行（any-hit）：any-hit 会把「同名相对路径存在于多个插件目录」的歧义引用静默放行，违背归档件 design D1「精确、零误报」性质；本件取唯一命中放行，多重命中维持报出待人工裁决（与 2026-11-29 草稿 evo-knowledge-anchor-inline-shorthand-resolution 的 D1 同口径）。
- 回退仍存在「根相对笔误恰好命中插件同名文件」的残余放行面，靠「唯一命中 + 跳过 node_modules 等豁免目录 + 根路径优先」收敛到可接受范围；体检定位是提示而非硬门，误报代价高于漏报代价。
- 一级子目录界：知识页锚点惯例均为「插件目录/相对路径」两层形态（dsh-plugins 现存域页同构），一级遍历已覆盖；遍历成本与页面 token 数线性，体检日频可忽略。

## 风险

- 在途件 evo-knowledge-audit-pending-consumption 同函数已改判定链，其实现已随提交 34e1467c0 落地（任务全勾），无落地排序冲突；本件只在其相邻分支插入回退。
- 重复草稿：`evo-knowledge-anchor-inline-shorthand-resolution`（2026-11-29 创建）与本件目标、交付物重合且未进入实现。本件为唯一执行件，落地后该草稿按重复件关闭；两件 MUST NOT 并行派发（见 proposal.md 划界）。
