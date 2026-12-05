## Deliverables

```yaml
- path: agents/code-fix.md
  kind: modify
- path: tests/test_code_fix_contract_wave_gate.py
  kind: new
```

## 1. 波次提交前定向校验契约

- [ ] 1.1 agents/code-fix.md：修订波次提交契约（44-49 邻域「先 commit 再验证」段）——每组 commit 前置廉价定向校验：对本组触碰文件对应的 .test/*.test.ts 执行 esbuild bundle 加 node 直跑（秒级），失败当场修复后再提交；写明跳过条件（无 .test 对应物的组不校验、校验超时跳过并留痕不阻塞提交）
- [ ] 1.2 agents/code-fix.md：写明承重件是定向 esbuild+node 校验而非 tsc --noEmit（项目 tsconfig include 通常不含 .test/，对测试文件失败形态无效）；收尾一次性验证不阻塞 commit 与「MUST NOT 跑全量回归套件——回归由框架负责」（123-125 邻域）两条现行边界原文保留

## 2. 测试

- [ ] 2.1 tests/test_code_fix_contract_wave_gate.py：契约文本断言——含波前定向校验 MUST 条款、无 .test 跳过条款、收尾验证不阻塞与全量回归禁令保持（形态参照 tests/test_code_review.py 对 429 throttle 条款的文本断言）
- [ ] 2.2 tests/test_code_fix_contract_wave_gate.py：回归断言 wave_cap 分档注入（core/code_fix.py:2552 wave_cap_for_groups 与 prompt_builder 注入点）及契约渲染不受修订影响