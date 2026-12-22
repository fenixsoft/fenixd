# 验证报告：narrow-review-fix-loop

> ⚠️ 本报告由框架于 2026-12-18T05:26:34Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-18T05:26:28.291621+00:00+run-result@mtime1797571592821780266

## 结论：✅ 通过（verified）

**状态：verified — 15/15 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 15/15 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 15 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 11.75M |
| 本链增量 Token（输出） | 0.12M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| cli-admission-predicate-matrix | 台账准入谓词矩阵：finding_admitted 纯函数对 major 任意类别、critical、category 归一化（去首尾空白、小写）后的 minor+correctness/security、severity 漂移值域归一（high/medium→major、low→minor）、regression- 前缀豁免（含 low 档）、all 档全准入逐项准入；未知 severity 字面量（normalize_severity 原样透传的未知档位）、minor 非 correctness/security 类别、空类别 minor、info、未知档位、非 dict 输入逐项不准入（tasks 1.1，spec review-ledger-admission「台账准入谓词」） | pass | 0/2 | - |
| cli-admission-upsert-skip-and-count | 入口丢弃与计数：upsert_findings 在临时台账上 20 条发现（12 准入 + 8 不准入），断 skipped_admission==8、inserted==12、台账文件无不准入条目痕迹；切 all 档（项目 config.yaml）后同批次 skipped_admission==0，已入账 12 条按精确指纹命中计 updated==12，此前被丢 8 条补插入 inserted==8，台账共 21 行且含全部此前被丢措辞（tasks 1.2，spec review-ledger-admission「入口丢弃与计数」「all 档兼容旧口径」） | pass | 0/2 | - |
| cli-admission-config-fallback-and-template | 准入配置与回退缺省：ledger_admission_config 对非法值 everything 回退 defect、词表内 all/defect 原样生效、键缺失回退 defect；.fenix/config.template.yaml 的 admin.code_review 注释段含 ledger_admission 说明（tasks 1.3，spec review-ledger-admission「准入配置与回退缺省」） | pass | 0/2 | - |
| cli-dedup-similar-merge-positive | 两级去重正向：精确指纹归一命中不新增；同文件 ±30 行措辞漂移合并进既有 open 条目（alias_titles 追加、fingerprint/item_id/status 不变、last_seen_at 刷新、merged_similar 计数）；相似命中 resolved 条目不重开且 recurrence_count 递增。既有 e1 指纹以产品 fingerprint() 复算预置，使第三条同归一标题发现构成精确指纹命中（tasks 2.1/2.2，spec code-review-items「指纹去重」） | pass | 0/2 | - |
| cli-dedup-similar-boundaries | 相似合并负例边界：行距 80 超窗不合并（相似度达标）、相似度 0.0 不合并（行距达标）、缺 line 既有条目不参与比对、alias_titles 上限 5 超出丢最早（命中措辞与既有标题相似度 0.788 达标）、准入丢弃的 info 发现不参与相似合并且台账零痕迹（tasks 2.1/2.2，spec code-review-items「远距离或低相似不合并」） | pass | 0/2 | - |
| cli-new-test-suites-core-green | 准入与相似去重测试套件绿：tests/test_review_ledger_admission.py、tests/test_code_review_dedup_similarity.py 存在且 pytest 全过（tasks 6.1/6.2/6.5 交付物） | pass | 0/4 | - |
| cli-new-test-suites-lane-green | 对照文件与写入卫生测试套件绿：tests/test_code_review_recent_titles.py、tests/test_code_fix_write_hygiene.py 存在且 pytest 全过（tasks 6.3/6.4 交付物） | pass | 0/4 | - |
| cli-prompt-contract-anchors | 审查/修复提示词契约锚：agents/code-review.md 含「发现准入」段与 recent_titles_path 占位符引用、agents/code-fix.md 含「写入卫生」段与台账编号注记禁令；两个提示词契约测试套件（test_agent_prompt_contract_code_review/code_fix）全过（tasks 3.1/3.2/4.1/3.4/4.3） | pass | 0/6 | - |
| cli-fixture-seed-ingest-stats | 夹具数据供给：向验证夹具项目 scheduling-showcase（仓外运行时目录，每轮 prepare 复位）写入 .fenix/code-review/ingest-stats.json 哨兵统计（inserted=7301/merged_similar=42/skipped_admission=190/policy=defect，写后回读校验）与 .fenix/code-review/fix-progress.json 的 chain_rollup 卫生三键哨兵（12/3/1，tasks 4.2 口径），供下游 api/web 场景验证入账统计透出、fix-progress 卫生三键透出与质量页文案 | pass | 0/4 | - |
| api-config-echo-default | GET /api/config 回显 Fenix Harness 主项目 code_review.ledger_admission 键且缺省值为 defect（tasks 1.4 config_admin 缺省登记，spec review-ledger-admission「准入配置与回退缺省」） | pass | 0/2 | - |
| api-config-validation-writeback | 配置校验与写入回显（夹具项目级作用域）：POST /api/config?project=scheduling-showcase 词表外值 ledger_admission=everything 被拒 400；合法值 all 写入后回读为 all，再写回 defect 回读 defect（tasks 1.4 校验 400，spec review-ledger-admission「非法值回退缺省」「设置页写入与回显」的后端回路；夹具 config 每轮复位无生产影响） | pass | 0/5 | - |
| web-settings-ledger-admission-control | 设置页质量面板台账准入控件形态：/settings 页质量页签内周期性代码审查开关（data-testid=code-review-enabled-switch）可见，且存在键注记为 admin.code_review.ledger_admission 的下拉控件标签（先例控件统一带键注记，tasks 5.4，spec review-ledger-admission「设置页写入与回显」控件面）；页面无控制台错误。navigate 出处：/settings 路由 core/dashboard/static/src/app.tsx:419，?tab=quality 深链选签（settings/index.tsx:129-192 initialTabFromUrl 读 hash query，QualityPanel 仅 activeKey==='quality' 挂载 settings/index.tsx:900），控件插入锚 core/dashboard/static/src/pages/settings/components/QualityPanel.tsx:808-825 | pass | 0/4 | - |
| api-progress-ingest-stats | 读侧透出：GET /api/code-review/progress?project=scheduling-showcase 的 ingest_stats 为对象且 skipped_admission==190、policy==defect、merged_similar==42（依赖前置夹具统计写盘，tasks 5.2，spec review-ledger-admission「入账统计落盘与读侧透出·读侧透出」） | pass | 0/5 | - |
| api-fix-progress-hygiene-keys | fix-progress 透出卫生三键：GET /api/code-review/fix-progress?project=scheduling-showcase 响应顶层含 chain_rollup 对象且 chain_rollup.hygiene_comment_lines_added==12、hygiene_item_id_annotation_lines==3、hygiene_oversize_items==1（tasks 4.2 读侧沿转导原样透传，三键位于 chain_rollup 内——core/code_fix.py FIX_PROGRESS_DEFAULT.chain_rollup 与 _chain_rollup_snapshot 键名口径；夹具播种链终局 rollup 哨兵，spec code-fix-lane「修复写入卫生核查」） | pass | 0/5 | - |
| web-quality-ingest-line | 质量页审查卡片显示上轮入账文案：夹具项目质量分面页签在台账统计在位时渲染次级文案行，含 inserted=7301、merged_similar=42、skipped_admission=190 的数字组合（双语键渲染，断言只依赖数字与档位字面，不依赖界面语言措辞）。依赖前置夹具统计写盘。navigate 出处：/projects/:name 路由 core/dashboard/static/src/app.tsx:414，quality 分面 core/dashboard/static/src/pages/projects/list.tsx:2733-2738，hash 路由 query 随 hash 传递 list.tsx:2647 | pass | 0/5 | - |

## 本轮场景集变更

场景集与持久化集一致，无变更。

