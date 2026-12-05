# 设计：锚点简写引用解析回退

## 改动点（单仓：fenixd）

1. core/knowledge.py check_anchor_references 判定链（:892-:905）：在 (proot/path).is_file() 失败分支前插入有界回退——遍历 proot 一级子目录试 (subdir/path).is_file()，命中即放行；子目录集合限定一级、不递归，保证有界。
2. tests/test_knowledge_anchor_check.py：扩展既有目录放行用例组——补「插件内实存简写 token 不报」「根与插件均不存在仍报」两例。

## 权衡

- 解析式回退 vs 前缀放行：前缀放行（凡 tests/ 开头即放）会把真悬空同前缀引用一并静默，弃用；解析式回退以存在性兜底，无误放行面。
- 一级子目录界：知识页锚点惯例均为「插件目录/相对路径」两层形态（dsh-plugins 现存域页同构），一级遍历已覆盖；遍历成本与页面 token 数线性，体检日频可忽略。

## 风险

- 在途件 evo-knowledge-audit-pending-consumption 同函数已改判定链（任务全勾待批/归档），落地顺序须在其后，冲突面收敛在同分支相邻行，rebase 语义对齐即可。