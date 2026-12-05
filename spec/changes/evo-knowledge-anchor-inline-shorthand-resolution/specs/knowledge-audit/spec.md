# 能力：knowledge-audit（行内简写锚点回退解析）

## 需求

### R1 行内简写回退解析
- check_anchor_references 对按仓库根解析失败的行内锚点 token，MUST 按 <仓库根>/<一级子目录>/<path> 逐个一级子目录回退探测；恰好一个一级子目录命中实存文件时放行不报「锚点悬空」。尾斜杠目录形态 token 不走本回退（其放行仍由既有目录级 is_dir 分支判定）。

### R2 精度保持
- 零命中或两个及以上一级子目录命中时 MUST 维持「锚点悬空」报告；按仓库根可直达解析的 token 与目录级尾斜杠放行分支（evo-knowledge-audit-pending-consumption 1.1）行为 MUST NOT 改变。

### R3 检查面不变
- 修正只作用于体检病灶⑥（锚点存活检查）；MUST NOT 触碰 validate_knowledge 硬门与行数硬顶检查。