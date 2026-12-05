## Deliverables

```yaml
- path: core/knowledge.py
  kind: modify
- path: tests/test_knowledge_anchor_check.py
  kind: modify
```

## 1. 判据修正

- [ ] 1.1 core/knowledge.py：check_anchor_references 判定链（892-905 行区域）在仓库根 is_file 失败分支前增加一级子目录有界回退解析——命中即放行、全不中才报悬空；保持目录级放行分支与「悬空不进硬门、不机械自删」语义不变

## 2. 测试

- [ ] 2.1 tests/test_knowledge_anchor_check.py：补「插件内实存简写 token 不报悬空」「仓库根与插件目录均不存在仍报悬空」两用例；既有目录级放行三例（实存尾斜杠目录不报、缺失目录仍报、文件级不回归）不回归