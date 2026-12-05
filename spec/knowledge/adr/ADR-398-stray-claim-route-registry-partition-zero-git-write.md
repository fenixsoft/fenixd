# ADR-398：untracked 内容型散件的认领出路走运行时 registry 分区——零 git 写、零 .gitignore 追加、仅接 escalated 通道

date: 2026-12-05
status: accepted

## Context

人类在主树进行中的内容创作（如 fenixd-website 的 articles/ 目录）会被 untracked 散件盘点判为无主散件进入信号循环：同路径连续多日发 info 信号，升级唤起的处置 run 归档后次日同路径再现且内容增长——archive/ignore/delete 三裁决对持续创作的内容型散件全部错配（归档出路被实证无效、ignore 方向性错误会把内容资产脱库、delete 不可逆）。既有会话归因探测对已离场的人类创作会话结构性命不中，指纹随内容演进每改一次即重置宽限，info 级信号循环无出口。首现提示自动起草的 gitignore 草案把内容目录误标「运行时产物目录」建议预防性 ignore（多条 evidence 在案），照抄即脱库。

## Decision

1. 认领出路是运行时 registry 状态而非仓库规则：人工认领经裁决选项把目录登记进 `.fenix/stray_untracked_registry.json` 的新独立分区 `claimed_dirs`（路径前缀键控、条目载 claimed_by/claimed_at），周期盘点建档前按 claimed 前缀集剔除计数并注记 evidence。认领零 git 写、零 .gitignore 追加、不触碰内容文件本体——registry 属 `.fenix/*` 忽略的运行时状态、无入库变更载体；照抄清单条目追加 .gitignore 会让内容目录脱库，`.gitignore` pathspec 提交留痕先例不适用于认领。后续新增散件出路时同此划界：放行类出路落 registry 分区、不落仓库 ignore 规则。
2. claimed_dirs 必须是独立分区，MUST NOT 复用既有 whitelist「白名单脱落」分区（指纹键控、语义为 gitignore 放行路径脱落登记）——语义撞车会让两类登记互相污染。
3. 认领裁决仅接 escalated（major）通道：两档 info 信号维持只告警不接线（收录即破防 ADR-295 降噪裁定）；认领是人工已见告警后的主动出口，不是自动处置。
4. 认领前缀集从清单文件路径归组推导（最浅全 untracked 祖先目录），MUST NOT 认领到含 tracked 内容的祖先目录或仓库根——认领面过宽会遮蔽真实无主散件的盘点信号。
5. 首现草案按目录性质分类：含 .md/.html 源文件且非 `.` 前缀 tmp 目录惯例的目录判定为内容目录，不落「运行时产物」ignore 草案、改建议「核对归属后提交入库或认领登记」；构建产物草案收敛到 `.` 前缀 tmp 子目录粒度，不扩大到项目源码目录。

## Consequences

- 内容型散件获得不脱库的终局出路：escalated 告警上一键认领后同路径退出盘点信号面，归档-再现循环终止；被认领目录的后续演进不再产生任何散件信号。
- 误认领的代价被结构限定：入口仅 escalated（人工已见告警后主动触发）、条目载 claimed_by/claimed_at 可审计、resolve_note 留痕可回溯撤销；判据误判方向保守（内容目录被误判为产物目录时仍走旧草案，粒度修复只可能更窄不可能更宽）。
- 既有语义零触碰：whitelist 分区、归因探测、宽限与升级时钟行为不变；两档 info 降噪设计不破。
