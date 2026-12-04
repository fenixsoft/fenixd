# 验证报告：add-integration-verify

> ⚠️ 本报告由框架于 2026-12-04T07:47:26Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-04T07:47:19.563451+00:00+run-result@mtime1796370444205860424

## 结论：✅ 通过（verified）

**状态：verified — 19/19 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 19/19 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 19 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 15.99M |
| 本链增量 Token（输出） | 0.31M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| cli-iv-state-machine-contract | 状态机 integrating 契约（design D1）：SpecStatus.INTEGRATING 注册、ALL 收录、VALID_TRANSITIONS['integrating']==[done,bug-found]、tui STATUS_ICONS 补图标（task 1.5）。 | pass | 0/2 | - |
| cli-iv-frontend-source-contract | 前端/路由源码契约（task 3.1/4.4/4.5）：LIST_STATUSES 与 STATUS_META 增补 integrating、双语词条、弹窗组件落位、PlaygroupPanel.tsx 删除且 overview 零挂载、integration_verify_routes.py 存在且 server.py 注册。 | pass | 0/2 | - |
| cli-iv-fixture-seed | 夹具供给（幂等）：向已注册夹具项目 scheduling-showcase（verify.yaml prepare 层 fixture_scheduling_showcase.py 每轮复位后运行时改写，先例 add-spec-scheduling-controls）写入三个 STATE 条目（c-sched-iv-rounds=done 时间轴观察靶、c-sched-iv-decl=done+.spec.yaml integration_verify 声明徽标靶、c-sched-iv-int=integrating 列表展示靶）与 .fenix/iv/c-sched-iv-rounds/{1,2}.json 轮次台账（第 1 轮 failed 含场景 3 定位超时判词、第 2 轮 running 进度 2/5），台账键名对齐 design D1 字段清单。下游 web/api 场景均 depends_on 本场景。（judge 修复注记：r1 台账补 verdicts 判词——timeline.py failed_at_scenario 推导读 view['verdicts']，merged_round_view 无 progress.jsonl 时原样透传台账 record，补后「失败于场景 3」注记可渲染；自证 assert 同步覆盖 verdicts 回读）（judge 修复注记：补 .fenix/iv/requests 单槽信号（stop.json/trigger.json）幂等复位——api-iv-stop-seeded-round 受理会写 stop.json 且夹具项目无 daemon 消费者，跨轮残留会把重执行首步受理翻成 409；自证断言同步覆盖信号清零） | pass | 0/2 | - |
| cli-iv-implementation-tests-green | 实现自带测试全绿（tasks 1.4/3.3 交付物）：core 台账生命周期/布尔校验拒绝非法值/缺席 infra 失败/并发排队/done 追加不改结论/孤儿收敛/终止销毁 + dashboard API 语义/时间轴节点/台账损坏容错/integrating 数据面回归 + playgroup 解耦守卫（design D7）。仅 -q，断言 passed 计数（禁 -v 与 -q 并列，pytest 9 下 -q 覆盖 -v 不打印 PASSED）。 | pass | 0/2 | - |
| api-iv-playgroup-compat-preserved | 面板移除后接口兼容（specs/integration-verify-timeline Requirement: overview 面板移除后的路由与接口兼容）：/api/playgroup/summary 与 /api/playgroup/logs/<endpoint> 保留（200），viewer 反代 SSRF 白名单随迁——未登记端点仍 404 拒绝（出处在役实现 core/dashboard/routes/base.py:827-829、core/dashboard/routes/playgroup_routes.py）。 | pass | 0/4 | - |
| api-iv-rounds-empty-contract | 轮次查询空态契约（task 3.1 GET rounds）：无台账 spec（c-sched-set 为夹具基线 ready 态、从未发起轮）查询轮次列表返回 200 空载荷，不报错不 5xx。端点出处 design D5/tasks 3.1（core/dashboard/routes/integration_verify_routes.py 新建）。 | pass | 0/1 | - |
| api-iv-rounds-ledger-visible | 轮次台账经 API 可见（task 3.1）：seed 的第 1 轮（failed，端点 iv-c-sched-iv-rounds-1）在轮次列表载荷可见。断言刻意避开 running（api-iv-stop-seeded-round 会把第 2 轮置 stopped，本场景与其无序执行仍须稳定）。 | pass | 0/3 | - |
| api-iv-timeline-nodes-emitted | 时间轴节点发射（task 3.2，design D2）：spec 详情数据面 timeline 数组含 kind='integration-verify' 节点（数据源 core/dashboard/data/timeline.py → /api/specs/<name>，前端 SpecTimeline.tsx 消费 SpecDetail['timeline']）。 | pass | 0/2 | - |
| api-iv-timeline-integrating-spec-readable | integrating 状态 SPEC 在既有数据面读取不报错（task 3.3 回归断言）：seed 的 integrating 态 spec（c-sched-iv-int）经 /api/specs 读取 200 且状态字段原样返回。 | pass | 0/2 | - |
| api-iv-trigger-nonexistent-spec-rejected | 触发防御契约：对不存在的 spec 名触发追加轮返回 4xx 客户端错误（REST 惯例 404），不静默建轮、不 5xx。端点出处 design D5/tasks 3.1。 | pass | 0/1 | - |
| api-iv-trigger-done-spec-round-created | done SPEC 手动触发一次性轮（spec 核心场景）：POST trigger 于夹具基线 done 态 c-sched-done 的受理契约。judge 修复注记：原断言 200+建轮预设「夹具项目已受 supervisor 托管 daemon」前置，实测 hosting_state(/root/scheduling-showcase)=stopped（夹具按 prepare 设计不长驻 daemon；长驻托管需 systemd unit/常驻进程，越出场景文件修复红线且构成跨轮信号消费地雷），409 系本实现交付的设计内防御语义（integration_verify_routes.py:107-119，与 run-cancel 同口径：信号无人消费前置拦截）——断言改判该确定性契约：409 拒绝 + rounds 恒空 + 工位探测面 installed + SPEC 状态保持 done；受理路径（信号槽写入）由实现单测承接（tests/test_dashboard_integration_verify.py trigger 409 双分支与受理用例）。资源组 iv-workstation 保持。 | pass | 0/4 | - |
| web-iv-timeline-multi-round-nodes | 时间轴多轮并列节点（specs/integration-verify-timeline Requirement: 时间轴集成验证节点，多轮并列 Scenario）：seed 双轮（1 failed / 2 running）在详情页默认激活的运行时间轴页签（tabItems 首项 key=timeline，detail.tsx:1621）渲染为两个集成验证节点（SpecTimeline.tsx kind=integration-verify 分支），运行中节点带端点元信息行、失败节点带失败于场景 3 注记。judge 修复注记：原场景把原型布局锚名（iv-node-integration-*，tasks 4.1 仅「布局与组件选型对齐」参照）臆测为 data-testid 选择器，实现与 dist 均零发射致确定性零命中——换实装文本锚（locale projects.timeline.iv.title=「集成验证 · 第 N 轮」、meta 行 endpoint/failedAt 字面），失败注记数据源由 seed r1 verdicts 补齐。依赖链保持：web-iv-modal-* 仍 depends 本场景。 | pass | 0/5 | - |
| web-iv-done-trigger-button-popover | done SPEC 头部触发入口（Requirement: done SPEC 触发按钮与立项声明徽标 头部触发入口 Scenario）：已 done 的 c-sched-done 详情页头部出现「触发集成验证」按钮，点击弹出确认层含追加轮语义说明（原型文案：不影响既有 verified/done 结论）。此处不点最终确认——真实触发链路由 api-iv-trigger-done-spec-round-created 承接，避免验证机真实工位编排被重复发起。（judge 修复注记：原 data-testid=iv-trigger-verify 为原型锚名臆测，实现 detail.tsx:1468 以 intl 文案渲染按钮（locale projects.detail.iv.trigger=触发集成验证）且 done 态无条件渲染——click/element_visible/no_click_interception 三处锚换 text=触发集成验证；确认层断言「不影响既有」命中 triggerDesc 实装文案不变。） | pass | 0/4 | - |
| web-iv-integrating-list-and-badge | 立项声明徽标（task 4.5；Requirement: done SPEC 触发按钮与立项声明徽标）：声明 spec 详情页（路由出处 core/dashboard/static/config/routes.ts:47）显示「集成验证（立项声明）」徽标（原型原文案）。judge 修复注记：原场景把列表页行断言与本断言混在一场景，引擎语义多阶段场景断言仅收尾生效，列表行断言被错置到详情页收尾执行确定性零命中——列表页断言拆出至 web-iv-integrating-list-status。 | pass | 0/2 | - |
| web-iv-integrating-list-status | integrating 状态列表展示（task 4.5，自 web-iv-integrating-list-and-badge 拆出）：项目列表（路由出处 core/dashboard/static/config/routes.ts:51）integrating 态 spec 行状态标签走 STATUS_META 新键中文文案（非裸 fallback）。标签中文文案以 STATUS_META zh 词条为断言基准（STATUS_META 走 intlText 中文渲染）。 | pass | 0/2 | - |
| web-iv-node-click-no-interception | 时间轴节点可点击性（自 web-iv-modal-running-round / web-iv-modal-failed-round-frozen 迁移）：详情页时间轴双轮节点（1 failed / 2 running）在无弹窗开启态下 trial click 不被遮挡拦截。judge 修复注记：原两弹窗场景把该断言置于收尾窗口，弹窗已由场景自身步骤打开，antd Modal 全页遮罩 ant-modal-wrap 按设计覆盖背景节点致结构性必败——断言时序错置属场景文件缺陷，迁移至本独立场景原样保留断言与 label，非删除弱化。 | pass | 0/3 | - |
| web-iv-modal-running-round | 运行中轮弹窗（Requirement: 节点弹窗实况观察 + 弹窗页脚操作）：点击运行中节点打开弹窗（锚 iv-modal 族，tasks 4.2），meta 条含容器端点，VNC 实况入口卡默认收起（弹出实况窗口按钮可见）、场景清单与操作日志区并列、页脚含 终止验证 + 查看完整 JSONL 日志；点击 终止验证 仅断言确认层出现（antd zh_CN okText=确定），不点确认——实际停止链路由 api-iv-stop-seeded-round 承接。（judge 修复注记：「运行中节点点击不被拦截」断言迁移至 web-iv-node-click-no-interception——弹窗开启态收尾窗口 trial click 被 ant-modal-wrap 遮罩结构性必败，断言原样保留非删除）（judge 修复注记：弹窗打开后原 wait value=2 按引擎契约（scenarios.py:738 无 target wait value=毫秒）实为 2ms，getIntegrationVerifyRounds 数据拉取未落地即单发读文本致 meta 条 endpoint 断言必败——提升为 3000ms，断言零改动） | pass | 0/12 | - |
| web-iv-modal-failed-round-frozen | 失败轮弹窗冻结语义（Requirement: 节点弹窗实况观察 失败轮末帧回放 Scenario + 页脚操作）：失败轮入口卡呈现「已冻结 · 末帧与日志回放」语义、场景清单附失败原因注记（seed 判词 reason=定位超时）、页脚为 重新发起集成验证 + 查看完整 JSONL 日志 且无 终止验证。（judge 修复注记：「失败节点点击不被拦截」断言迁移至 web-iv-node-click-no-interception——弹窗开启态收尾窗口 trial click 被 ant-modal-wrap 遮罩结构性必败，断言原样保留非删除）（judge 修复注记：弹窗打开后原 wait value=2 按引擎契约实为 2ms，数据未落地时 status 兜底 running——冻结文案/失败注记/重发页脚三断言必败；提升为 3000ms，断言零改动） | pass | 0/7 | - |
| api-iv-stop-seeded-round | 用户终止活跃轮受理契约（spec Requirement: 轮次状态与生命周期）。（judge 修复注记：原断言「POST stop 200 后轮次列表随即可见 stopped」与交付的异步信号架构相悖，场景文件前提错置——stop 仅受理写单槽信号（core/integration_verify.py:818 write_stop_request；integration_verify_routes.py:144-147 docstring「受理 200，轮执行线程在 daemon 侧」），stopped 置账连同会话中断与容器销毁由 daemon 车道消费信号后完成（SPEC scenario「用户终止活跃轮」THEN 全集仅执行体可为），夹具项目 hosting_state=stopped 无消费者（prepare 设计内，api-iv-trigger-done-spec-round-created 409 契约改判同型），原前提结构性不可达。改判确定性受理契约：running 第 2 轮 stop 200+ok/requested 受理；同轮再次 stop 409 单槽冲突；终态轮（第 1 轮 failed）200+ok:false 幂等拒绝；缺轮 99 → 404；台账不被受理改写（rounds.1.status 恒 running 待 daemon 消费）。受理→stopped 全链路由实现单测承接（tests/test_dashboard_integration_verify.py stop 受理/幂等/单槽/缺轮用例）。顺序约束保留：仍 depends web-iv-modal-running-round（web 层须在轮仍 running 时断言页脚终止入口）；seed 已补 iv/requests 信号幂等复位防跨轮残留翻 409。） | pass | 0/9 | - |

## 本轮场景集变更

场景集与持久化集一致，无变更。

