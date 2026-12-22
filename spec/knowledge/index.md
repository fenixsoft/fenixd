# 知识真相源
> 最后更新：2026-12-21 17:53 UTC+8

本项目知识按**能力域**组织：域内一能力一页，只装当前生效的业务规则；
历史演变见各页「溯源」段与 `spec/archive/`。能力页由存量回填批次逐步产出，
各域导航页先行登记能力条目（能力页落盘后升级为链接）。

## 能力域

> 分组与编号为**纯导航层展示**：域 slug、目录名与机器接口不变；组归属由蒸馏 run 维护，重组须用户定调。

### 1 项目与规格（4 域 · 45 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 1.1 | [project-management](domains/project-management/_domain.md) | 项目的发现接入、描述信息（项目简介中英双语两键落盘、按界面语言自动切换显示）与生命周期控制（daemon 启停 systemctl 双轨/软删除）。含项目初始化骨架播种与针对 SPEC 的冻结/删除停止语义。 | 8 | 2026-12-16 17:34 |
| 1.2 | [planning-generation](domains/planning-generation/_domain.md) | SPEC 的原生生成链路：从需求澄清到 proposal/design/tasks 成文。planner 出题阶段的产物硬门、契约情报与性能治理同属此域。 | 6 | 2026-12-05 13:12 |
| 1.3 | [ui-prototyping](domains/ui-prototyping/_domain.md) | 界面原型确认环：SPEC 起草阶段用「真组件、假数据」的高保真原型对齐界面意图，浏览器批注迭代至批准入库。批准后以双通道契约约束后续 AI 实现与评审（原型纯视觉参照、无约束力），原型控制台 vendor DEV 警告非缺陷判读；任意 http(s) 活页 URL 的界面调试批注环（fenix-ui-debug，dashboard 反向代理同源接入）同在此域。 | 4 | 2026-12-14 18:23 |
| 1.4 | [spec-lifecycle](domains/spec-lifecycle/_domain.md) | SPEC 全生命周期：起草评审门（spec-review）与驳回恢复、晋升（含中文标题晋升硬门）/手工激活/定时解冻调度、并发治理与内容完整性门、起草收尾声明 lint 预检（与晋升同源五项单源）。归档链（手工/自动归档、归档态迁移与自动提交）与 fast-track 模式选择、状态机模型、立项与成文定调、SPEC 展示标题（display name，双语两字段）、文档影响声明的起草/评审/收尾三闸门同步也在此域。 | 28 | 2026-12-17 15:50 |

### 2 执行车道（6 域 · 186 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 2.1 | [dispatch-scheduling](domains/dispatch-scheduling/_domain.md) | SPEC 并发槽位与优先级调度、队列老化、依赖唤醒与兜底恢复。即时唤醒信号与事件投递完整性、秒挂冷却派发门控、派发前置 harness 可达性自检与 PATH 自愈、回落角色凭据预检与首派发冻结（降级试呼取证、稳态边沿降噪与告警生命周期对齐、版本白名单全车道一致拦截）、外部直写 STATE 的 testing 跃迁即时派发、调度重试计数记账（耗尽冻结/解冻复位清零/真实计数陈述）也在此域。 | 13 | 2026-11-27 17:55 |
| 2.2 | [implementer-lane](domains/implementer-lane/_domain.md) | 实现车道的任务协议与交付物门禁：tasks.md 进度同步/回写、验收偏差申报、结果文件契约与自检、回归委托。交付物声明与归属仲裁（声明分诊/争议治理/搬迁回写）、WIP 检查点与任务产物归属也在此域；引擎受理门 fail-open 语义与行为探针装配纪律（worktree_manager=None 桩、义务段零注入）也在此域。 | 29 | 2026-11-16 23:24 |
| 2.3 | [verify-pipeline](domains/verify-pipeline/_domain.md) | 验证管线全链：runner 引擎与场景生命周期、验证环境预检与依赖供给、prepare↔regression 回归收编一致性预检、serve 范围矩阵与实例回收。场景冻结/打捞/schema 单源与时长字段单位契约、多形态场景模型（web/cli/api）与资源互斥、场景环境耦合红线。验证报告门、裁决证据留存、视觉基线与并行回退等质检机制同属此域。 | 65 | 2026-12-05 10:15 |
| 2.4 | [verdict-adjudication](domains/verdict-adjudication/_domain.md) | 验证裁决与证据：裁决产物的产生与门检、证据分类与归因可信度、裁决结果与失败语义。查重与重合成、缓存复验、env 类失败的豁免握手、场景修订处置出口、judge 修复申报受理指纹门（零进展拒收与探针义务）、env 归因证据门（量测+窗外对照双要件）与 judge 重跑硬上限的修复推进豁免也在此域。裁决在 Dashboard 的可见性与结果文件兜底读取同属此域。 | 31 | 2026-12-05 13:22 |
| 2.5 | [code-review-lane](domains/code-review-lane/_domain.md) | 周期性代码审查车道：注册/调度（夜间静默窗跨窗顺延）、scope 两档、分片直写落盘、进度聚合与停滞看门狗。审查发现台账与质量分面（快照核销含观测集跨链累计与链内新入账保护带/三态分派/指纹 + 邻域相似两级去重与终态复发新建）、审查台账准入门（major+ 或 correctness/security 的 minor 有限缺陷集、入口丢弃计数、入账统计透出）、发现转修复 SPEC 生成、全仓审查并发约束与 429 三层节流（缺省降档/跨 run 记忆折减/run 内记忆条款/止损停派不自审）与限流终局续跑、覆盖缺口终态降格与续审武装（批次计划声明收尾对账/风暴止损收场强制降格沿 tick 续审）、早退机械判定与同迭代即时接管（计划缺批 ∧ 成功终态/锚 gap_kind 分类/批次计划接管/连续早退信号/风暴收场不即时接管）、重启排水 checkpoint 旗标批边界响应与 writeoff 锚即时续审、全仓兜底周期（full_every_days 到期改跑全仓档、覆盖完整水位与设置页可调）。实现期收尾 ocr 审查（异步车道 + join 门）及其配置调优。 | 23 | 2026-12-21 12:11 |
| 2.6 | [code-fix-lane](domains/code-fix-lane/_domain.md) | 缺陷修复车道：两路激活与批循环编排、批内并行处置、波次提交前定向校验门禁（.test 对应物 esbuild+node、tsc 不承重，见 ADR-399）、批收尾回归门与失败明细映射、批收尾修复写入卫生核查（注释行/编号注记行/超限条目三指标留痕不阻断）、回归契约缺失 fail-closed 与无测试体系四探针豁免（无测试体系按合法省略结案零信号，见 ADR-397）。合并门纯标记放行与弃件留证、回归异常熔断与零失败面收口、修复批自愈重试预算分档、disabled 终态收口双面登记（告警+todo、判重与重触发窗口重置）。合回冲突定向救回、夜间静默窗投递守卫、审查发现分级修复节奏、链安全停车程序与回归提醒车道 marker 豁免口（disabled 免信号仍拦批、waived 视同 regression 段已满足放行批）同在此域。 | 30 | 2026-12-19 01:11 |

### 3 运行时与守护（7 域 · 141 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 3.1 | [agent-runtime](domains/agent-runtime/_domain.md) | Agent 进程托管与信号处理、非交互运行契约、提示词文件化、agent 产物语言解析（SPEC 级 locale 覆盖优先于项目 locale、按实现对象归属选粒度、提示词末尾注入段运行时声明）。run 产物留存与判死 run 终态产物保全捞回、超时与轮次上限生命周期、提示词层效率治理。run_metrics 计量的网关零用量终局回填、planner-plan 车道输出纪律与审查/修复车道输出纪律也在此域。 | 22 | 2026-12-17 15:50 |
| 3.2 | [harness-integration](domains/harness-integration/_domain.md) | 多 harness 接入：以进程边界为唯一接缝（SpawnSpec 进、归一化事件出），把「换 harness」收窄为「实现 adapter + 部署注册」。HarnessAdapter 协议与 claude 字节级平移、fenix-dsh Bundle 与 DshAdapter 事件投影、切换治理、dsh web 会话组织（分组判据/registry 写约束/归档 API 通道/会话流 append 闸）、dsh-web 重启对在飞会话 turn 的 dispose 语义与会话内自重启禁令，与 Fenix Harness 侧会话自动卫生（确定性标题/run 终态多 attempt 全量归档）。run jsonl 以 claude stream-json 形状为唯一 canon；CLAUDE_PID watchdog 为显式豁免面。 | 9 | 2026-11-27 17:42 |
| 3.3 | [run-resilience](domains/run-resilience/_domain.md) | 运行守护与失败韧性：超时监督与挂死判别、失败分类与错误归因降噪、失败计数与预算分档。运行清扫、重派循环治理、诚实退出收敛、状态写原子性与幂等、孤儿态探测（含纯归因停泊豁免）、纯归因停泊与恢复重派防重放、CLI 重试退避与环境阻塞止损。arbiter 车道故障分级（infra/judgment）与前置自检复位也在此域。 | 32 | 2026-11-16 23:57 |
| 3.4 | [recovery-continuity](domains/recovery-continuity/_domain.md) | 中断恢复与续做：daemon 中断、停机与重启后的完整恢复链——现场保全、保留分支续做、存活核验、遗留处置。恢复监视告警、取消保持恢复与验证断点。 | 15 | 2026-11-17 08:43 |
| 3.5 | [daemon-runtime](domains/daemon-runtime/_domain.md) | daemon 进程生命周期、单例与托管链、启动序列与排水语义、计划内重启排水窗与在飞 run 保护（checkpoint 旗标批边界响应、writeoff 锚即时续审）。托管链 systemd 承载层（unit 安装、on-failure 重启策略与 supervisor 退出码协议、EnvironmentFile 环境承载与捕获 PATH 卫生）同属此域。结构化日志单事件读写治理。宿主环境已知脆弱面登记。Windows 原生承载链（PowerShell 安装链、安装链可观测性与制品骨架完整性、harness CLI 解析单源与确定性 spawn 失败分类、服务环境注入与自检、dockur 过机验收通道与双平台 CI）也在此域。框架与插件自动更新闭环（版本发现、周期检查、一键换装与回滚、新插件自动注册、源码形态降级、镜像与代理下载通道、编排进程韧性与救援兜底）也在此域。 | 23 | 2026-12-21 17:53 |
| 3.6 | [worktree-vc](domains/worktree-vc/_domain.md) | 实现工作树的隔离、播种、回读与卫生：spec 锁终态释放与陈锁清扫、已合并分支宽限期自动回收、分支基线解析单源口径、冻结 spec 清理豁免。实现分支合回主树与推送的全生命周期纪律（推送 git 子进程凭证双腿确定性、推送 git 环境预检 N/A 终局短路、done 态退避周期扫描续推、推送交付完整性守护 tip 前进断言与启动领先对账）；主树 WIP 占用归因单源、周期盘点与滞留升级（退场遗留判别三件齐与 commit_stray_wip 处置正解前置实测三件）、untracked 散件滞留升级与认领登记出路（registry claimed_dirs 分区零 git 写、首现草案按目录性质分类，见 ADR-398）、白名单文件脱落巡检、升级告警指纹入库认领自动核销与同族升级条目降级注写及 aging 派生痕迹指纹链随批收口；交互会话主树 git 操作纪律（并发会话 stash 污染防线）。 | 36 | 2026-12-18 13:33 |
| 3.7 | [workstation-integration](domains/workstation-integration/_domain.md) | Fenix Harness 侧对 fenixd-playgroup（独立仓）Windows 测试工位的消费集成：集成验证车道（立项声明、机械验证后自动追加与 done 追加一次性轮、integrating gate 随态判定、轮次台账与单槽信号、每轮独占容器 CLI 编排、agent 场景执行留痕、轮次提示词契约与 VNC 可见性口径、判词接收时刻台账、轮次销毁语义、缺席降级）与其 dashboard 观察面（时间轴节点、轮次弹窗 VNC 实况/场景清单/日志尾读）；playgroup 数据面契约（探测双面、viewer 反代、JSONL 尾读）与 fenix-playgroup 探测式技能面（含工位会话语义与已知坑承载）同在此域，核心车道零感知解耦边界贯穿。 | 4 | 2026-12-18 13:27 |

### 4 模型与成本（2 域 · 36 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 4.1 | [provider-models](domains/provider-models/_domain.md) | LLM provider 注册表与角色模型分配（含快速分配）、候选链与 failover（dispatch 环与八条 LLM 车道）、瞬断治理与熔断、限流配额重置感知与派发冻结。provider 引用校验与分配失效划界。计费配置、分级配置与设置界面的配置体系、Provider 手动健康检测。 | 22 | 2026-11-17 09:01 |
| 4.2 | [cost-observability](domains/cost-observability/_domain.md) | run 成本采集与本地计价、预算与费控治理（token 预算三档告警、judge 近满额度压缩与收敛复验子集化）。延迟/进度/耗时观测（含单 run 停滞累计越线告警——判据纯函数单源、终态时长双源、可见性纯留痕与升级档受控重派划界、车道级停滞日累计记账与阈值告警、停滞事件请求体积与逐停滞明细、扫描面含归档与对账自证）、run 记录流呈现可读性与产物保留策略。 | 15 | 2026-12-17 15:55 |

### 5 前端交互（3 域 · 78 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 5.1 | [dashboard-frontend](domains/dashboard-frontend/_domain.md) | 跨项目仪表盘前端。覆盖现产六页（概览/项目列表/SPEC 详情/配置/运维/帮助）与指挥中心的页面规则、全站统一标题栏与 chrome 染色、全站浅/深双主题（三档偏好缺省跟随系统、首帧防闪烁、嵌入宿主跟随、token 单源、ProLayout 主色族 scope 按档切双通道）、全站界面语言中英双语（三档语言偏好缺省跟随系统、首帧语言防闪烁、en 目录 zh spread 回退、三层消息面单源边界、后端组装标签路由层翻译与目录键登记守卫、嵌入态宿主跟随）、antd 表格与滚动纪律、行内弹层点击与行级导航隔离（portal 合成事件冒泡）、移动端卡片流编排、SPEC 状态标签（含 blocked 处置相位三态）。另有 dsh 面板桥集成（嵌入挂载/工作区行项目导航含上游断供静默分支与陈旧会话判读/右缘页签直达/设置停靠/插件宿主偏好跟随的 cordis 服务闸）、dsh web 访问面（入口账号密码登录、连接基线、设置 UI 契约、侧栏同款新会话按钮、非安全上下文剪贴板写降级）、Bento 磁贴视觉条款（12px 圆角、跨域镜像不引用）、帮助文档体系与项目/SPEC 深链 tab 题（document.title 组合）。 | 56 | 2026-12-19 01:11 |
| 5.2 | [dashboard-platform](domains/dashboard-platform/_domain.md) | 跨项目 Web 仪表盘的服务端与平台层：独立服务进程、实例生命周期（常驻承载唯一支点=unit、双轨重启协议）、增量数据管线、分块请求体解码派发、写类请求 token 凭据闸与 /files/ 源码资产收窄。按需生成类任务与指挥中心聚合同属此域。 | 16 | 2026-12-17 10:36 |
| 5.3 | [mobile-adaptation](domains/mobile-adaptation/_domain.md) | dashboard 前端在窄屏视口（<768px）下的适配规则：断点统一、信息密度、触控目标、渐进披露与越界布局优先。 | 8 | 2026-11-16 20:42 |

### 6 运维与自愈（2 域 · 62 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 6.1 | [admin-ops](domains/admin-ops/_domain.md) | Administrator 自愈 agent、健康监视与异常探测（daemon_errors 升级面自愈签名豁免注册表，含 provider 链失败签名族双子串锚定）、超龄告警催办（未处理升级/信号类告警 24h 附载与 72h major→critical 升档）、处置留痕与运维记录视图、维护型工作登记台账。人工裁决选择题（含人类专属九项执行排除集门、链上白名单空集二分归因、快照与实时解析双通道贯通渲染读侧、env 修复回执与回归提醒缺失两桶补全注册）、告警生命周期与调查叙事读侧（生成已退役）、告警台账 disposition 闭合通路矩阵（aging 子集人工清账、处置收尾 run 组联动、滞留对账、指纹链关联收口、归档通道独立署名联动）、运维菜单告警徽标（告警消费面唯一收敛运维页）、告警面板验证夹具种子、请求型信号前置探测闭环、孤儿处置生效核查收敛与代际判定、环境阻塞族处置闭环自动接续重验直通道与回执落地校验。升级处置链（Admin→Arbiter→人工）的路由配额与链痕协调、链上处置台账即时闭合与 choice 链上执行、链终点推荐项分级自动执行、可观测配置（含处置链视图签名配额列表前端分页）、Arbiter 自主裁决车道、处置黑名单救回机械防线、admin 唤起并发认领守卫、SPEC 软删除/归档双通道联动关闭关联告警与悬空告警丢弃幂等收口。 | 43 | 2026-12-16 17:34 |
| 6.2 | [self-evolution](domains/self-evolution/_domain.md) | 每日定时自省与聚合口径（归窗键以 run 终态事件时刻为准）、框架自进化车道（条目复核与 SPEC 起草立项，条目保留清理含 pending 有界配额保护）、产物契约校验与部分接受、架构师 agent。陈旧代码自愈及其冷却保护、关键路径陈旧预检、todo.md 写路径防护、主树 run 删除禁令机械防线、arbiter 立项通道退役注记。 | 20 | 2026-12-05 13:12 |

### 7 工程与质量（4 域 · 25 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 7.1 | [test-engineering](domains/test-engineering/_domain.md) | 测试套件自身的结构、隔离与守卫。全量回归的声明、执行与展示。测试基建版本控制与忽略规则收敛（`.test/` tracked、忽略规则两类可归因、attic 留档区）、Docker 集成测试环境（一键编排、凭据注入与网络故障判别）与 sink/store/服务装配链的真实工厂集成断言纪律也在此域。 | 18 | 2026-11-27 17:55 |
| 7.2 | [build-gates](domains/build-gates/_domain.md) | 仓库构建层面的前置把关：交叉编译检查等编译级门禁，在提交前与实现 run 收工自证前拦截构建类缺陷。 | 1 | 2026-10-12 08:31 |
| 7.3 | [codebase-structure](domains/codebase-structure/_domain.md) | core 后端代码的结构组织与结构类重构纪律：包分层、门面转发契约、巨型类与超长函数拆分。平台抽象层（PAL 单点分发、POSIX syscall 零散落守卫、全库进程模型不变量与 win32 双后端）也在此域。 | 5 | 2026-11-16 20:55 |
| 7.4 | [time-semantics](domains/time-semantics/_domain.md) | 全链时间语义：时间原语单源、时区分层约定（存储 aware UTC / 渲染本地）、naive 时间戳唯一解读策略。静态守卫防回潮（零豁免棘轮 + 已知红基线临时登记、epoch 日分桶 UTC 日桶口径）与存量调用点迁移稳态。 | 2 | 2026-11-27 17:55 |

### 8 文档与知识（2 域 · 22 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 8.1 | [docs-help](domains/docs-help/_domain.md) | 读者分层的框架使用文档体系（ADR-403）：`docs/help/` 写给使用 Fenix 开发的用户、`spec/knowledge/` 写给维护者与 agent；文档集内容契约（读者任务五组分组 IA、全局唯一编号、写作契约七类禁止形态、语义 SVG 门面图与贯穿示例、元信息头、重叠内容单源）。Dashboard 帮助中心（文档/图片伺服 API、语义 SVG 运行时内联、连续截图图库归并（相邻独立截图并排 2–4 张缩略卡，网站同构）、小节 TOC 折叠/站内搜索/上下篇/导航双语与 HELP_DOC_ORDER 递归注册守卫）、帮助文档机械检查器（链接/锚点/图片/哨兵双写/知识页符号/可读性与读者身份六项检查随 full-suite 门）、llms.txt agent 可读索引通道、文档行为承诺的可执行断言（docs-claims：查语义找 claims，与 lint 的查结构分工）、保障机制与调度治理规则同篇两节的「治理与保障」篇、对标调研产出的帮助文档改进基线也在此域。 | 11 | 2026-12-19 23:30 |
| 8.2 | [knowledge-atlas](domains/knowledge-atlas/_domain.md) | 知识真相源（`spec/knowledge/`）子系统：目录契约（含代码锚点段与退役即删不墓碑）、归档蒸馏管线（含重试台账自动闭环与终局出口两通道〔双证据改判+龄期挂起〕，见 ADR-400）与 `_inbox/` 候选区回填管道、ADR 决策索引、项目知识页签与配置开关等机制能力。存量回填、周期体检（审计触发时点门缺省 04:00、锚点目录级放行与简写引用回退、待人工发现 todo 逐页登记）、退役 runbook、Graphify 关系图等维护车道与 index-first 消费纪律；真相源只装当前生效业务规则，归档 SPEC 承担历史职责，两者以溯源链接互指。 | 15 | 2026-12-21 14:01 |


### 9 框架定位与对标（1 域 · 1 能力）

| 编号 | 能力域 | 简介 | 能力数量 | 更新时间 |
| --- | --- | --- | --- | --- |
| 9.1 | [framework-positioning](domains/framework-positioning/_domain.md) | 框架对外定位口径与能力对标基线：独有领先支柱、系统性差距边与优先级需求清单的登记面，供立项排期与对外宣传检索。 | 1 | 2026-12-03 09:29 |


## 决策记录

- [ADR 索引](adr/index.md) — 跨 SPEC 架构级决策（编号、状态、一句话摘要）
