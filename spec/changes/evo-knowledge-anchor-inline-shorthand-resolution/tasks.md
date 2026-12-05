## Deliverables

```yaml
- path: core/knowledge.py
  kind: modify
- path: tests/test_knowledge_anchor_check.py
  kind: modify
```

## 1. 判据扩展

- [ ] 1.1 core/knowledge.py（check_anchor_references 悬空判定分支，现 :947 (proot / path).is_file()）：对根解析失败的行内锚点 token 增加一级子目录回退探测——恰好一个一级子目录下 (子目录/path) 为实存文件时放行不报悬空；零命中或多重命中维持「锚点悬空」报告；根解析可直达的 token 与目录级尾斜杠放行分支（:937）行为不变。

## 2. 测试

- [ ] 2.1 tests/test_knowledge_anchor_check.py：新增回退解析用例——插件目录唯一命中不报悬空、两个一级子目录同名命中仍报、零命中仍报、仓库根可直达 token 不受回退影响、目录级尾斜杠放行与行号违例判定不回归。