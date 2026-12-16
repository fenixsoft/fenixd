# 验证报告：add-english-titles-for-active-specs

> ⚠️ 本报告由框架于 2026-12-16T09:22:55Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-16T09:22:49.697684+00:00+run-result@mtime1797412974142343491

## 结论：✅ 通过（verified）

**状态：verified — 13/13 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 13/13 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 13 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 1.12M |
| 本链增量 Token（输出） | 0.03M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| verify-live-complete | 活跃集审计：verify 退出 0 并打印全部活跃 SPEC 核对数，全部同时具备非空 title 与 title_en（出处 spec-chinese-title/spec.md『Scenario: Backfill completeness』、tasks.md 2.3 收尾检查） | pass | 0/2 | - |
| list-live-no-stragglers | 活跃集盘点：list 输出为空（回填后无缺 title_en 散兵）（出处 spec-chinese-title/spec.md『Scenario: Straggler detection』活跃收尾态、tasks.md 2.3） | pass | 0/2 | - |
| live-set-idempotent-byte-identical | 真实活跃文件幂等重写：取活跃集中首个带 title_en 的 .spec.yaml，用其当前英文标题原值重跑 set，文件内容哈希必须前后一致（出处 design.md D1 行级字节保全、spec-chinese-title/spec.md『Scenario: Idempotent re-run』活跃态验证、tasks.md 2.2） | pass | 0/2 | - |
| fixture-set-insert-after-title | 夹具树（--root 指向 /tmp 临时树，不触碰真实 spec/changes/）：有 title: 行时在其后插入一行 title_en，注释、键序与其余字节逐行保全（出处 spec-chinese-title/spec.md『Scenario: Byte-preserving insertion』、tasks.md 1.1） | pass | 0/2 | - |
| fixture-set-append-no-title-line | 夹具树：.spec.yaml 无 title: 行时，title_en 追加到文件末尾且原有字节保持为前缀（出处 tasks.md 1.1『append at end of file when no title: line exists』） | pass | 0/2 | - |
| fixture-set-replace-existing-title-en | 夹具树：已带 title_en 的 .spec.yaml 重新 set 时原位替换该行（只改值不挪位），其余行不变且全文恰有一条 title_en 行（出处 tasks.md 1.2『replacement of an existing title_en』） | pass | 0/2 | - |
| fixture-set-idempotent-rerun | 夹具树：同参数连续两次 set，文件最终恰有一条 title_en 行且两次落盘内容哈希一致（出处 spec-chinese-title/spec.md『Scenario: Idempotent re-run』） | pass | 0/3 | - |
| fixture-set-refuse-yaml-unsafe | 夹具树：set 收到含『: 』序列的非 YAML plain-scalar 安全标题时退出非 0，且目标文件字节零触碰（出处 spec-chinese-title/spec.md『Scenario: Unsafe title is refused』、tasks.md 1.1） | pass | 0/2 | - |
| fixture-set-refuse-unknown-name | 夹具树：set 收到无对应 .spec.yaml 的 SPEC 名时退出非 0，不创建 spec/changes/<name>/ 目录、不触碰既有文件（出处 spec-chinese-title/spec.md『Scenario: Unknown change name is refused』、tasks.md 1.1） | pass | 0/2 | - |
| fixture-list-straggler-verify-incomplete | 夹具树（一个完整 + 一个缺 title_en 的散兵）：list 只打印散兵目录名；verify 退出非 0、打印 FAIL 行与『2 checked, 1 failed』统计（出处 spec-chinese-title/spec.md『Scenario: Straggler detection』） | pass | 0/2 | - |
| pytest-backfill-script-suite | 脚本行为单测套件全绿：tests/test_backfill_spec_title_en.py 15 项（12 函数，其中 unsafe 值拒绝为 4 参数化）全部通过；断言文案为 -v 输出真实形态，参数化用例只断稳定前缀（出处 tasks.md 1.2） | pass | 0/5 | - |
| knowledge-page-provenance-line | 知识页 spec-chinese-title.md 收尾就位：『存量回填』规则含本 SPEC 回填说明与 verify 审计命令，溯源段含 add-english-titles-for-active-specs 引用行（出处 tasks.md 3.1、proposal.md Docs Impact knowledge_pages） | pass | 0/3 | - |
| live-title-en-quality-scan | 活跃集数据质量扫描：全部活跃 .spec.yaml 的 title 与 title_en 非空、title_en 长度 5-80 字符且经 yaml.safe_load 前缀读回与原串一致（出处 proposal.md What Changes『5-80 characters, YAML plain-scalar safe』、design.md G1/D2） | pass | 0/2 | - |

## 本轮场景集变更

当前稳定场景集共 13 个（第 1 轮）。

- 首轮写入 13 个场景

