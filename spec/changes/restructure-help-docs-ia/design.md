## Context

docs/help/ 平铺编号结构（16 篇正文 + README）+ 游离部署手册 docs/install.md（942 行）。P0（fix-help-center-delivery，依赖前置）承载交付止损：图片端点、注册守卫（平铺 docs/help/*.md 断言，本篇 help-doc-registry-guard 将其升级为递归）、断链过渡修复、过时点清零——P0 spec 文档已落、实现随依赖链先行流转，本篇 MUST 在 P0 归档后进入实现（守卫升级与前端路径解析任务以 P0 归档态为起点）。本篇为结构重组，迁移面大，设计重点是**归置决策一次定死、迁移三阶段推进**。

对标依据：九家平台文档共性（Diátaxis 四分法与分组 IA 是通行做法，Kiro 的 steering/docs、Devin 的 Docs/Changelog 分区同构）；分组判据=读者任务（学会/操作/查阅/排障），与知识真相源的能力域分组互为两态（help 面向人类读者、knowledge 面向机器与维护者）。

约束：
- 知识页纪律（spec/knowledge/domains/docs-help/）：章节文件增删改名用 git mv 保历史；变更后全目录检索旧文件名（含 #锚点）零命中；新增小节放既有小节后、不改既有标题文本（防锚点断裂）。
- 框架交付纪律：实现 Agent 在隔离 worktree 内工作，主树 git 操作由框架处理；交付物按新路径存在性对账。
- 交叉引用面广：docs/help 内部互链、知识页路径引用、根 README、skills 提示词均可能引用旧路径。

## Goals / Non-Goals

**Goals:**
- 一次迁移到位的分组 IA，全部旧路径清零，交叉链接全量有效
- 双写收敛为单源（治理数值、Provider 键名路径、10↔11 边界）
- 09 深浅再平衡、14 扩写、每篇元信息头
- 帮助中心端到端支持子目录（API、守卫、前端导航/图片/侧栏）

**Non-Goals:**
- 不新增章节（安全隐私/API 参考/升级迁移/最佳实践归 P2）
- 不做小节 TOC/搜索/上下篇/反馈组件/llms.txt（P2）
- 不改文件名编号、不重排 16 篇的编号语义（防全仓锚点断裂）
- 不改 09 全键条目的内容口径（只重排结构与拆段；内容修订仅限 :301 拆分所涉段落）
- 不建空的 integrations/ 组（无内容不立组，P2 视新章内容再立）

## Decisions

- **D1 组集合与归置映射（一次定死）**：

  | 组 | 文档（文件名不变） |
  |----|----|
  | getting-started/ | 01-quick-start、02-concepts、03-lifecycle |
  | guides/ | 05-verification、07-governance-safeguards（合并篇，见 D3）、08-dashboard、16-prototype-annotation |
  | reference/ | 04-cli、09-config、10-artifacts、11-logs、14-knowledge-atlas |
  | runbooks/ | 12-faq、13-self-update、15-dsh-harness-runbook |
  | 根级 | README.md（索引）、install.md（自 docs/install.md 收编）、images/（静态图保持根级） |

  Alternatives: 按 Diátaxis 原味四分（tutorials/how-to/reference/explanation）——中文命名语境与现有章节气质不合，且 how-to/explanation 边界对本集不自然；按 persona 两分（新手/运维）——粒度太粗失去导航价值。四组按任务判据是两者折中。
- **D2 编号保留为组内序号、文件名不改**。重编号会断裂全仓 `NN-xxx.md#锚点` 引用与知识页路径锚（收益仅视觉整齐）；组内排序按编号自然序，16 号在 guides/ 的编号不连续无碍。
- **D3 06/07 合并方向与载体**：`git mv docs/help/07-safeguards.md docs/help/guides/07-governance-safeguards.md`（保 07 路径历史），06-governance.md 内容吸收为「调度治理规则」节（数值口径：预算/重试/告警分级/冷却期/熔断），与「保障机制」节（声明 lint/门禁/守卫/自愈链路）同篇两节；06-governance.md 删除（kind: delete）。Alternatives: 06 为载体——保障机制是读者更高频入口（README 运维路径首推），07 承载减少高频路径断裂。冷却期数值在合并篇内单源呈现（06:275 与 07:140 双写点消灭）。
- **D4 install.md 收编形态**：`git mv docs/install.md docs/help/install.md`，根级附录、登记进 HELP_DOC_ORDER、README 目录表列「附录」。代码内「install.md §N」prose 指引（core/self_update.py:313、core/spec_gen.py:243,249、core/platform/win32.py:1863,1951,2116,2159、core/agent_runner/failure_model.py:61）不改——文件名未变仍可检索到，代码改动不属于文档 SPEC 的必要面。根 README 与 13 号（runbooks/13-self-update.md→../install.md）链接更新。
- **D5 帮助中心路径适配口径**：`HELP_DOC_NAME_RE` 升级为允许一层组目录（`^[A-Za-z0-9._/-]+\.md$`），`resolve().is_relative_to(HELP_DOCS_DIR)` 校验不变（`..` 片段被归属校验拦截）；清单端点返回相对路径并新增 `group` 字段（值=路径首段，根级为空）；排序动线 HELP_DOC_ORDER 相对路径化，未登记兜底保留。前端侧栏按组分区（组标题：入门/指南/参考/运维手册/附录），`?doc=` 参数改相对路径；文档内相对链接与 img src 以**当前文档所在目录**为基解析（现行实现以 docs/help/ 根为基锚定相对链接与 img src，就此改为当前文档目录锚定）。
- **D6 元信息头为静态行**：`> 最后更新：YYYY-MM-DD ｜ 适用版本：≥ v<仓库当前版本>`，日期取修订当日、版本号以仓库根版本定义实况为准；CI 过期提醒归 P2 docs lint，本篇不建机制。
- **D7 三阶段推进**：阶段一结构迁移与后端机械适配（git mv+链接修订+HELP_DOC_ORDER/NAME_RE/清单端点/守卫/既有 API 用例，全量测试绿——文档迁移与后端适配 MUST 同批交付：迁移后清单端点 iterdir 平铺扫盘、既有 API 用例与守卫断言必然失败，纯文档提交会被 full-suite 质量门拦截）→ 阶段二前端适配（分组侧栏/相对路径/图片锚定，全量测试绿）→ 阶段三内容收敛与元信息头（合并/收缩/扩写，含从 ORDER 摘除 06 临时登记项，全量测试绿）。每阶段一个提交粒度，回滚以阶段为单位。借自 2026-09-21-refactor-dashboard-data-module 的分阶段纪律。

## Risks / Trade-offs

- [锚点断裂：#锚点链接指向改标题后的目标] → 遵守「新标题新增、既有标题不改文本」纪律；3.x 内容修订任务各自带锚点 grep 复核
- [旧路径残留引用（知识页/skills/根 README 之外的面）] → 1.2 全仓 grep 16 个旧文件名 + docs/install.md 旧路径零命中作为验收
- [守卫与 API 清单对 images/ 的误判] → 守卫断言限定 `**/*.md` 且排除 images/ 目录；清单端点本就仅收 .md
- [16 号图片相对路径变化] → images/ 保持根级，guides/16 内 src 改 `../images/…`，前端按当前文档目录解析可达
- [迁移与内容修订混在一个提交导致回滚粒度粗] → D7 三阶段提交纪律
- [worktree 内大量 git mv 与主树状态冲突] → 实现 Agent 仅在自己分支操作，主树合并由框架调度；不分批触碰主树
