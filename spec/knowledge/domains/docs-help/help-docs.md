# 帮助文档集（docs/help/）

<!-- knowledge: capability=help-docs rev=3
     sources=spec/archive/2026-09-10-add-dashboard-help-center,spec/changes/restructure-help-docs-ia -->

框架仓库 `docs/help/` 下面向人类读者的中文使用文档集：以当前代码为唯一事实来源，系统讲解完整开发流程、状态机、CLI、验证体系、治理规则与故障排查。

## 规则

- 文档集构成：`docs/help/` 由「根级 `README.md` 目录索引 + 根级 `install.md` 部署手册附录 + 四组分组正文（`getting-started/` 入门、`guides/` 指南、`reference/` 参考、`runbooks/` 运维手册）」组成，`docs/help/images/` 静态图片目录保持在根级。组归置映射固定：`getting-started/` 收 01-quick-start、02-concepts、03-lifecycle；`guides/` 收 05-verification、07-governance-safeguards、08-dashboard、16-prototype-annotation；`reference/` 收 04-cli、09-config、10-artifacts、11-logs、14-knowledge-atlas；`runbooks/` 收 12-faq、13-self-update、15-dsh-harness-runbook。两位编号保留为**组内序号**（文件名不改、组内按编号自然序，跨组编号不连续属正常）；文档迁移一律 git mv 保留文件历史。每篇正文有唯一一级标题且非空；README 目录表按四组+附录呈现（组题：入门/指南/参考/运维手册/附录），保留「新用户入门」与「运维排查」两条阅读路径。目录契约以本页为准；保障机制内容并入 `guides/07-governance-safeguards.md`（与调度治理规则同篇两节），其内容契约由 `docs-safeguards-chapter` 能力页承载。
- 元信息头：每篇正文与 `install.md` 在主标题之后、首段之前携带静态元信息行 `> 最后更新：YYYY-MM-DD ｜ 适用版本：≥ v<仓库当前版本>`；日期取修订当日，版本号以仓库根版本定义实况为准，逐篇一致。CI 过期提醒不属本契约（P2 docs lint）。
- 重叠内容单源：跨文档重复的机制与数值描述收敛为单源——告警冷却期等治理数值仅在「治理与保障」篇（`guides/07-governance-safeguards.md`）完整呈现；Provider 隔离的配置键名与目录路径仅在配置参考篇（`reference/09-config.md`）出现，概念篇只作概念描述+链接；`reference/10-artifacts.md` 与 `reference/11-logs.md` 开头互列「本篇管什么/不管什么」边界块并互相指向。
- 覆盖范围（按主题域考核，不随章号漂移）：完整开发流程（安装→初始化→启动→提需求→自动循环→审批推送）落入快速上手与核心概念；状态机全部状态与合法转移（含 blocked→ready 人工恢复、verified→done、pushed 终态、门禁逃生门与冻结机制）落入生命周期篇；fenix-* skill 与 bin/ 辅助脚本、fast-track 与 full 模式选择标准落入 CLI 篇；三步验证流水线、verify.yaml 契约、场景冻结、verdict 分类与修复循环落入验证篇；优先级/并发/三类预算/重试退避/超时监督/自动恢复/merge 熔断/fix 族谱收敛/告警分级/重启协议与保障机制原理落入「治理与保障」篇（每条规则配「对用户意味着什么」说明）；Dashboard 与帮助页用法落入 Dashboard 篇；分级配置合并、热更新与全部配置键落入配置篇；STATE.md、SPEC artifacts、Deliverables 声明段、runs/verify-progress/admin_alerts/todo.md/PROJECT_LOG.md 落入数据地图篇；日志的内容语义、轮转与归档落入日志篇；故障现象→根因→处置落入 FAQ 篇。
- 图表纪律：文档中所有示意图（架构、流程、状态转移、时序）一律以 `mermaid` 围栏代码块承载，禁止 ASCII 字符画；架构图（核心概念）、端到端流程图（快速上手）、stateDiagram-v2 状态图（生命周期）、验证流水线图（验证篇）、告警分级流向图（治理篇）五类必备图必须在场。
- 以代码为准：文档描述的行为以当前代码实现为准；README.md 或 config.template.yaml 与代码缺省不一致的点按实际行为书写，并在配置篇集中设「模板值与代码缺省不一致」小节逐条澄清，结论为「实际生效值以项目 config.yaml 为准」。
- 可读性与交叉引用：每篇文档不依赖阅读顺序即可理解（首次出现的术语给一句话解释或指向术语表）；相关主题之间用相对链接交叉引用（如治理篇→配置篇的具体键、FAQ→数据地图篇的排查文件）；抽取任一篇全部相对链接，目标文件必须存在于 `docs/help/` 且锚点指向的标题真实存在。

## 溯源

- 2026-09-10 2026-09-10-add-dashboard-help-center（spec/archive/2026-09-10-add-dashboard-help-center） — 建立文档集与撰写契约：README+编号章节结构、主题覆盖清单、mermaid 图表纪律、以代码为准与模板漂移点集中澄清、每篇独立可读与交叉链接有效性
- 2026-12-03 restructure-help-docs-ia（spec/changes/restructure-help-docs-ia/） — 结构契约升级为分组 IA（四组+根级 README/install，编号为组内序号）；新增元信息头与重叠内容单源契约；06/07 合并后保障机制不再是独立专章，覆盖范围改由「治理与保障」篇承载
