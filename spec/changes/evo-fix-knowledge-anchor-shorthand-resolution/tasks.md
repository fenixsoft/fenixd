## Deliverables

```yaml
- path: core/knowledge.py
  kind: modify
- path: tests/test_knowledge_anchor_check.py
  kind: modify
```

## 1. 判据修正

- [x] 1.1 core/knowledge.py：check_anchor_references 判定链（当前 :937-:950 区域；以分支表达式为准）在仓库根 is_file 失败分支前增加一级子目录有界回退解析——sorted 遍历一级子目录（`d.is_dir() and (d / path).is_file()`，排除 `_ANCHOR_SKIP_PREFIXES` 覆盖目录如 node_modules），**恰好一个命中即放行**；零命中或多重命中维持报悬空；保持目录级放行分支与「悬空不进硬门、不机械自删」语义不变

## 2. 测试

- [x] 2.1 tests/test_knowledge_anchor_check.py：补「插件目录唯一命中不报悬空」「两个一级子目录同名命中仍报」「仓库根与插件目录均不存在仍报」「仓库根可直达 token 不受回退影响」「node_modules 等豁免目录命中不计入」用例；既有目录级放行三例（实存尾斜杠目录不报、缺失目录仍报、文件级与行号不回归）不回归
