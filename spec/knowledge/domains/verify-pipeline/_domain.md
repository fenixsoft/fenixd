# 验证管线
> 最后更新：2026-12-05 10:15 UTC+8

验证管线。本域能力条目清单如下（能力页由存量回填批次逐步产出，落盘后此处升级为链接）。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [verify-runner-engine](verify-runner-engine.md) | 验证执行引擎（runner，场景集全量执行不裁剪） | 2026-11-04 17:07 |
| [verification-pipeline-modules](verification-pipeline-modules.md) | 验证管线模块化结构 | 2026-10-03 04:59 |
| [verify-process-lifecycle](verify-process-lifecycle.md) | 验证进程生命周期管理 | 2026-10-03 04:59 |
| [verify-preflight-gate](verify-preflight-gate.md) | 验证预检门 | 2026-10-03 04:59 |
| [verify-environment-sanity-gate](verify-environment-sanity-gate.md) | 验证环境健康门（探针、blocked-env 换算与两级 inconclusive 判据） | 2026-10-03 05:45 |
| [verify-lane-slot-exemption](verify-lane-slot-exemption.md) | 验证车道槽位豁免 | 2026-10-03 04:59 |
| [verify-unreachable-failfast](verify-unreachable-failfast.md) | 被测服务不可达快速失败 | 2026-10-28 10:02 |
| [verify-infra-retry](verify-infra-retry.md) | 验证准备失败 infra-retry 廉价重试车道（限次重派 + 宿主预检样板） | 2026-10-28 10:02 |
| [verify-deps-provision-default](verify-deps-provision-default.md) | 验证依赖供给缺省（hardlink 整树硬链接副本语义、gitignored 残留进执行根与场景守卫扫描面排除红线） | 2026-12-03 11:21 |
| [main-tree-deps-provision](main-tree-deps-provision.md) | 主树依赖供给 | 2026-10-03 04:59 |
| [worktree-test-server](worktree-test-server.md) | worktree 被测服务供给（含 playwright-cli 浏览器会话隔离纪律） | 2026-11-04 16:30 |
| [serve-scope-matrix](serve-scope-matrix.md) | 被测实例 serve 范围矩阵 | 2026-10-03 04:59 |
| [serving-dist-freshness-probe](serving-dist-freshness-probe.md) | verify run 前 dist 新鲜度探针与自动重建（mtime 只防陈旧不防污染） | 2026-11-10 11:20 |
| [verify-serving-reclaim](verify-serving-reclaim.md) | 验证服务磁盘回收 | 2026-10-03 04:59 |
| [verify-evidence-tiered-retention](verify-evidence-tiered-retention.md) | 验证证据分级留存（契约阈值缺省 10MB + 超阈值二进制以哈希旁证替代入库） | 2026-10-30 19:30 |
| [verify-contract-autodraft](verify-contract-autodraft.md) | 验证契约（verify.yaml）自主起草 | 2026-10-03 04:59 |
| [verify-contract-autodraft-ui](verify-contract-autodraft-ui.md) | 契约 AI 生成按钮 | 2026-10-03 04:59 |
| [verify-contract-signal-dispatch](verify-contract-signal-dispatch.md) | 验证契约信号派发 | 2026-10-03 04:59 |
| [autodraft-dispatch-dedup](autodraft-dispatch-dedup.md) | 契约自主起草派发去重 | 2026-10-03 04:59 |
| [verify-contract-preflight](verify-contract-preflight.md) | 契约前置预检与 serve 一致性静态检查（模板态巡检唤起草 + kind 集×serve/start 能力交叉校验三路径挂载 + 免唤起能力覆盖口径） | 2026-11-16 23:50 |
| [verify-contract-precheck-noise-reduction](verify-contract-precheck-noise-reduction.md) | 实现期契约预检降噪（前置窗口 info 级一次性、验证消费窗口 major 不变） | 2026-11-08 21:09 |
| [verify-contract-serve-sync](verify-contract-serve-sync.md) | 出题产物写盘/验收点契约 serve/ready 段位同步前置校验（info 级一次性情报信号携定向补段情报、不拦截不 replan、消费期门保留为最后防线） | 2026-11-16 23:50 |
| [regression-coverage-guard](regression-coverage-guard.md) | prepare↔regression 回归收编一致性预检（装配包未入回归声明面装载即 WARNING 不阻断、形态启发式保守跳过、模板双向收编指引、项目侧收编义务与 outputFile 互异、跨仓插件契约交付形态） | 2026-12-05 10:15 |
| [verify-scenario-freeze](verify-scenario-freeze.md) | 验证场景冻结 | 2026-10-03 04:59 |
| [verification-scenario-freeze](verification-scenario-freeze.md) | 场景冻结契约版本化 | 2026-10-03 04:59 |
| [frozen-scenario-schema-migration](frozen-scenario-schema-migration.md) | 冻结场景结构迁移 | 2026-10-03 04:59 |
| [frozen-scenario-salvage](frozen-scenario-salvage.md) | 冻结场景 dict 包裹机械拯救（冻结装载读端解包止损再装载、不可拯救转人工） | 2026-11-02 13:25 |
| [scenario-schema-single-source](scenario-schema-single-source.md) | 场景结构单源 | 2026-10-03 04:59 |
| [scenario-write-schema-gate](scenario-write-schema-gate.md) | 场景写入结构门 | 2026-10-03 04:59 |
| [scenario-timeout-unit-contract](scenario-timeout-unit-contract.md) | 场景时长字段单位契约（timeout/duration 秒单位单源口径与 1800 秒上限、超上限量级拦截、疑似毫秒换算嫌疑提示、提示词单位约定防漂移守卫） | 2026-11-17 00:07 |
| [scenario-static-defect-scan](scenario-static-defect-scan.md) | 场景静态缺陷扫描（模式表含端口残留/双汉字选择器/夹具打标+生产副作用规则族 R1–R5、存量场景集回扫 CLI，fail-open 情报不拦截） | 2026-11-27 18:25 |
| [scenario-defect-reroute-gate](scenario-defect-reroute-gate.md) | 场景缺陷改道门 | 2026-10-03 04:59 |
| [scenario-defect-reroute-stoploss](scenario-defect-reroute-stoploss.md) | 场景缺陷改道止损 | 2026-10-03 04:59 |
| [scenario-replan-consumption-gate](scenario-replan-consumption-gate.md) | 重规划场景消费门 | 2026-10-03 04:59 |
| [scenario-product-toplevel](scenario-product-toplevel.md) | 场景产物顶层契约（纯数组顶层 + dict 包裹机械解包 + 拒收反馈分类） | 2026-11-02 13:25 |
| [multi-kind-scenario-model](multi-kind-scenario-model.md) | 多类型验证场景模型（断言解析作用于未截断数据；web 断言 selector 必填与加载失败静默吞错判读签名；web 元素级断言对祖先 overflow 裁剪不敏感） | 2026-11-16 01:10 |
| [multi-kind-planning-guidance](multi-kind-planning-guidance.md) | 多类型场景规划指引 | 2026-10-03 04:59 |
| [multi-kind-report-compat](multi-kind-report-compat.md) | 多类型验证报告兼容 | 2026-10-03 04:59 |
| [parallel-scenario-planning](parallel-scenario-planning.md) | 并行场景规划 | 2026-10-03 04:59 |
| [verify-scenario-resource-mutex](verify-scenario-resource-mutex.md) | 场景资源组互斥（resource_group 同组在飞互斥 + flaky/env 豁免附同窗并行上下文） | 2026-10-13 21:36 |
| [interaction-contract](interaction-contract.md) | 交互契约与逐断言分诊 | 2026-10-03 04:59 |
| [visual-baseline-integrity](visual-baseline-integrity.md) | 视觉校验基线完整性 | 2026-10-03 04:59 |
| [visual-capture-robustness](visual-capture-robustness.md) | 视觉采集稳健性 | 2026-10-03 04:59 |
| [inconclusive-parallel-backoff](inconclusive-parallel-backoff.md) | 无结论重验并行降档（含降档覆盖字段 int/None 类型契约） | 2026-10-09 03:14 |
| [blocked-reverify-gate](blocked-reverify-gate.md) | BLOCKED 重验直通道 | 2026-10-15 02:25 |
| [verification-completion-gate](verification-completion-gate.md) | 验证完成门 | 2026-10-03 04:59 |
| [verify-report-gate](verify-report-gate.md) | 验证报告门 | 2026-10-03 04:59 |
| [verify-report-scenarios-sourcing](verify-report-scenarios-sourcing.md) | 验证报告场景明细读取源 | 2026-10-03 04:59 |
| [verification-report](verification-report.md) | 验证报告落盘即入库（写盘成功即单文件提交入库，场景段渲染合并进闸门单次提交） | 2026-10-30 21:26 |
| [push-closeout-report-commit](push-closeout-report-commit.md) | push 收口报告入库（done→pushed 收口单文件入库、失败降级不阻断） | 2026-10-06 06:29 |
| [verify-progress-copyback](verify-progress-copyback.md) | 验证进度回传 | 2026-10-03 04:59 |
| [verify-progress-sourcing](verify-progress-sourcing.md) | 验证进度读取源 | 2026-10-03 04:59 |
| [verify-reliability](verify-reliability.md) | 验证可靠性（judge 重跑上限与结果单源读取） | 2026-10-03 04:59 |
| [chrome-extension-verification](chrome-extension-verification.md) | 扩展项目验证（启动器与 chrome-extension:// 目标回退） | 2026-09-27 17:23 |
| [scenario-mock-and-seed-actions](scenario-mock-and-seed-actions.md) | 场景 seed 预置与 mock_api 离线拦截 | 2026-09-27 17:23 |
| [external-api-network-exemption](external-api-network-exemption.md) | 外部 API 网络错误豁免（external_net_errors_ok） | 2026-09-27 17:23 |
| [verify-late-result-terminal-guard](verify-late-result-terminal-guard.md) | 迟到验证结果终态丢弃守卫（非 testing 一律零副作用丢弃） | 2026-10-03 04:59 |
| [verify-dispatch-single-flight](verify-dispatch-single-flight.md) | verify 车道派发单飞（同 spec 在飞集合拒重、prepare 构建互斥、竞争类降级分流） | 2026-10-11 01:47 |
| [verify-inflight-lane-reclaim](verify-inflight-lane-reclaim.md) | verified 终态在飞验证车道回收（摘队列 + 按完整 run id 取消） | 2026-10-03 04:59 |
| [verify-result-stamp-contract](verify-result-stamp-contract.md) | 机械快道裁决产物的 role 来源戳契约 | 2026-10-03 04:59 |
| [verifier-infra-death-triage](verifier-infra-death-triage.md) | verifier 进程级死亡分流（0 轮/存活 <60s 主判据不进 bug-found、infra 台账限次重派、超限冻结暂挂、轮数与 stderr 素材回填） | 2026-10-30 23:11 |
| [legacy-degrade-prerequisite-gate](legacy-degrade-prerequisite-gate.md) | 新验证流程连续降级熔断（首降级照旧、第 2 次转 blocked+告警附原因链、spec 级 STATE 计数随成功/admin/解冻清零） | 2026-10-30 23:11 |
| [scenario-network-assertion](scenario-network-assertion.md) | 场景交互后网络请求断言（expect_network 挂交互步骤、静默收窗禁 networkidle、验收形态单点与 planner 契约同源） | 2026-10-30 23:39 |
| [scenario-env-coupling](scenario-env-coupling.md) | 验证场景环境耦合红线（共享账本改状态三重作用域、全局聚合量只断言形态、组件按钮文本容器作用域断言、断言只依赖语义形态） | 2026-11-12 17:50 |
| [web-runner-assertion-eval](web-runner-assertion-eval.md) | web_runner 断言求值时机按类型分层（交互桶视图切换感知窗口即时求值、流程桶后置不变、全程不可见回退后置）与交互断言失败载荷视图快照归因 | 2026-11-16 22:56 |
