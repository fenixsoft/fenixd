# 报告一：fenix docs/help 改进方案（对标 AI-Native SDLC 平台文档体系）

> 依据：docs/help 全量审计（17 文件 + install.md，证据附路径行号）+ 9 家一线平台文档体系实地调研（Factory / Port / Devin / Codex / Kiro / Cursor(Grok Build) / Spec Kit / OpenHands / Amp，全部为 2026-12-02 实抓，来源 URL 见报告二附录）。
> 定位：这是分析报告，不是 SPEC。落地时建议按 §5 路线逐项 `/fenix-new` 立项。

## 0. 一句话结论

fenix 的 docs/help **内容是真实的、契约意识是先进的**（有覆盖判据、反偏差纪律、锚点纪律），但**组织方式、交付质量与维护机制三个层面全面落后于一线平台**：结构上「编号即目录」平铺无分组；交付上帮助中心里 6 张截图全部裂图、存在越界断链；机制上所有文档纪律都是纯人工约定、无任何机器校验，且已被实际违规证伪。改进应先修交付破损（P0），再做 IA 重组（P1），最后补体验与 LLM 通道（P2）。

## 1. 现状诊断（全部有证据）

### 1.1 结构混乱

| # | 问题 | 证据 |
|---|------|------|
| S1 | **编号即目录、无分组**：17 行表格平铺，「入门/机制/操作/参考/运维」没有导航层分组，只靠 README 第 5 段两条软叙述路径 | `docs/help/README.md:9-27` |
| S2 | **三套排序并存且互相漂移**：README 数字序 ≠ Dashboard 后端 `HELP_DOC_ORDER` 阅读动线（03→06→05→07→09→11→14→10→04→08）≠ 知识页仍写「按文件名字典序」（与代码实况矛盾） | `core/dashboard/server.py:83-100`、`spec/knowledge/domains/docs-help/help-center.md:22` |
| S3 | **白名单硬编码漏登**：`HELP_DOC_ORDER` 漏登 16 号文档（2026-11-28 新增），靠「未登记者字典序追加末尾」兜底——新增文档必然掉队 | `core/dashboard/routes/help_routes.py:105-106` |
| S4 | **942 行的 install.md 游离在 docs/ 根**，帮助中心与 help README 均未收录，仅在根 README 与 13 号文档里被引用 | `docs/install.md`；`docs/help/13-self-update.md:5,220` |
| S5 | **runbook 与使用手册混编同一编号序列**：13（自动更新排障）、15（dsh 通道运行手册）是运维 runbook，却夹在 quick-start 到 config 的使用手册序列里，读者无法从编号判断文体 | `docs/help/13-self-update.md`、`docs/help/15-dsh-harness-runbook.md` |

### 1.2 内容质量

| # | 问题 | 证据 |
|---|------|------|
| C1 | **深浅悬殊**：09-config 624 行 vs 14-knowledge-atlas 74 行，差 8.4 倍；09:301 单段 300+ 字混杂 5 个主题（admin 五键 + legacy 链 + 两枚 YAML-only 键） | `docs/help/09-config.md` |
| C2 | **主题重叠双写**：06（治理）与 07（保障）按「原理/数值」口头拆章，告警冷却期在两处双写（06:275 与 07:140），两章各 19 处提「告警」；02 的 Provider 隔离节已含键名与目录路径，与 09:146、09:177 三写 | `docs/help/06-governance.md`、`07-safeguards.md`、`02-concepts.md:125-168`、`09-config.md` |
| C3 | **边界靠一句话口头约定**：10（文件地图）↔ 11（日志）的边界仅 `11:3` 一句「详见 10-artifacts」 | `docs/help/11-logs.md:3` |

### 1.3 交付破损（用户实际看到的损坏）

| # | 问题 | 证据 |
|---|------|------|
| D1 | **帮助中心内 6 张截图全部裂图**：16 号文档引 6 张 `images/16-*.png`，但后端白名单仅 `.md`（server.py:80）、无图片服务路由、前端 markdown 渲染无 img 处理 | `docs/help/16-prototype-annotation.md:22,28,34,38,106,121` |
| D2 | **越界断链**：13 号文档两条 `../install.md` 链接违反自家契约「链接目标必须存在于 docs/help/」，在帮助中心内同时是死链 | `docs/help/13-self-update.md:5,220` |
| D3 | **CLI 手册覆盖不全**：04-cli 只覆盖 8/9 个 skill，fenix-ui-debug 缺席（被塞进 16 号界面批注文档） | `docs/help/04-cli.md` |
| D4 | **mermaid 图覆盖极不均**：仅 6 篇有图、11 篇为零；帮助中心 mermaid 渲染失败时回退源码可接受，但纯中文长段落无图加重「混乱感」 | `docs/help/` 全目录 grep |
| D5 | **元信息缺失**：help 文档全部无「最后更新」时间戳、无版本对应关系（grep「最后更新」为零）；README.md:29 自认「README.md 与 config.template.yaml 存在若干过时描述」却未修 | `docs/help/README.md:29` |

### 1.4 覆盖缺口（对照平台类产品常规文档面）

- **安全与隐私**：无专章。Dashboard 的账号口令面、`/api/*` 鉴权、token 管理散落未成章（08 只写页面操作）。所有对标平台（Devin/Kiro/Codex/Port）均有独立 Privacy & Security 组。
- **API 参考**：`/api/*` 仅作为实现细节散落在 08:56,60,65,71,112、09:426，无「给集成者看的 API 参考」章。对标：Codex/Devin/Port 均有 OpenAPI 驱动的独立 API reference。
- **升级与迁移**：13 是排障视角，install.md §12 有版本演进，但没有独立「升级/回滚/数据迁移」章（回滚内容散在 FAQ 表）。对标：Kiro 的 Migration 组、Devin 的 migration-guide。
- **性能与容量**：仅 12-faq #15 吞吐排水一条，无系统性的规模/性能章节。
- **最佳实践**：无。对标：Devin best-practices 专区、Codex best-practices guide、OpenHands 9 个用例页。
- **国际化**：正文纯中文，而 Dashboard 本身 zh/en 双语、且有 en 目录回退机制——文档与产品语言能力脱节。
- **架构深图**：仅 02:17 一张 overview mermaid，无组件级/数据流文档（12 类 agent、验证管线、车道拓扑都值得一张图）。

### 1.5 维护机制缺位（最根本的「薄弱」）

- **零机械化校验**：CI（`.github/workflows/`）只有 release 与 windows-integration，`scripts/` 无 docs lint；唯一的 `tests/test_dashboard_help_api.py` 只测 API 行为（防穿越/标题解析），**不校验文档内容与链接**。
- **契约纯人工、已被证伪**：docs-help 域三份契约（help-docs.md、help-docs-contra-behavior-fix.md、help-docs-mechanism-coverage.md——覆盖判据/数值锚点纪律/锚点防漂移）全是人工纪律，13 号越界链接即违规实例。fenixd 自己的哲学是「确定性闸门 > Prompt 自觉」，文档治理恰恰全靠 Prompt 自觉。
- **知识页与代码漂移无人发现**：`help-center.md:22` 写「字典序」而代码是 `HELP_DOC_ORDER`，没有一致性检查。

### 1.6 帮助中心体验缺口

`core/dashboard/routes/help_routes.py` + `static/src/pages/help/index.tsx` 机制本身不错（实时读盘、防穿越、锚点平滑滚动、移动抽屉、`?doc=` URL 同步），缺的是：**无搜索**；目录仅文档级无小节 TOC；无上/下一篇导航；侧栏顺序靠硬编码清单（已漏登 16）；图片与 install.md 在中心内不可达；无文档反馈组件。对标：Mintlify 系（Devin/Cursor）⌘K 搜索 + Ask AI；Port 用 Kapa.ai「Ask AI」；GitHub docs 内置 "Search or ask Copilot"。

## 2. 对标提炼：一流平台的文档体系在做什么

从 9 家实抓结果提炼出对 fenix 适用的七条共性：

1. **Diátaxis 四层分层是事实标准**：教程（tutorial）/ 任务指南（how-to）/ 参考（reference）/ 概念（concept）显式分层。Devin 按 Get Started / Essential Guidelines（概念）/ Product Guides（how-to）/ API Reference 分组；Codex 有 Quickstart / how-to / reference / best practices；fenix 现在只有「入门(01)/排查(12)/参考(09)」三层雏形，runbook 混编其中。
2. **IA 有分组导航层，且分组按读者任务而非实现模块**：Kiro 按 surface（IDE/CLI/Web/Mobile）+ Features + Reference + Enterprise 分组，每页标 availability；OpenHands 按 Get Started / SDLC / Use Cases / Extend / Reference。fenix 的 17 个编号没有任何语义分组。
3. **Quickstart 是漏斗不是单页**：从安装到第一个价值主张链路固定（Kiro: Installation→Authentication→first-project；Codex: 安装→sign in→first task→best-practices）。fenix 的 01-quick-start 只有 84 行，且与根 README「三步跑通」重复建设。
4. **参考类文档与操作类文档物理隔离**：Codex 的 `developer-commands?surface=cli|ide` 同页切面、Kiro 的 Commands and Reference 独立组。fenix 的 09-config（624 行参考）与 06/07（操作概念）混在同一序列。
5. **版本化与更新日志是标配**：Devin release-notes 按年分组 + CLI/API/desktop 各自 changelog；Codex changelog + 每周 What's new + feature-maturity 标签；Kiro /changelog 独立于 docs 且按产品面过滤 + RSS。fenix 无任何 changelog。
6. **文档的 LLM 通道成为新标配**：Devin/Codex/Cursor/Port/Jules/Amp 全部提供 `llms.txt`（+`llms-full.txt`）与每页 `.md` 端点。**这对 fenix 有双重意义：fenix 的用户本身就在 agent 会话里用 `/fenix-*`，帮助文档的第一消费者经常是 agent**——现在 agent 只能读原始 markdown 文件，没有任何面向 agent 的文档索引与裁剪视图。
7. **搜索 + AI 问答 + 反馈闭环**：Mintlify 内置 Ask Assistant、Port 用 Kapa.ai、GitHub docs 用 Copilot 问答；fenix 帮助中心连关键词搜索都没有。

## 3. 改进方案

### P0 止损（一周内可完成，全是缺陷修复）

1. **帮助中心图片服务**：后端白名单加图片 MIME（`server.py:80`）+ 静态路由服务 `docs/help/images/`，前端 markdown 渲染加 img 处理（相对路径锚定 docs/help 根）。修 6 张裂图。
2. **断链治理**：13 号两条 `../install.md` 改为帮助中心内可达的形态（最简：把 install.md 纳入帮助中心目录并改用站内链接；或建立「install.md 不属于帮助中心」的显式约定并替换为根 README 锚点）。
3. **`HELP_DOC_ORDER` 注册守卫**：新增机械检查——`docs/help/` 下每个 `.md` 必须登记于 `HELP_DOC_ORDER`，未登记即测试失败（消灭 help_routes.py:105-106 的兜底语义）。顺手把 16 补登。
4. **README.md:29 的「过时描述」清零**：既然帮助文档已按代码校正，根 README 与 config.template.yaml 的过时段落应同步修正或加注指向，消除双源漂移。

### P1 结构重组（核心工程，建议单独立项）

1. **IA 重组为「分组导航」**，编号保留但降级为组内序号：

   ```
   docs/help/
   ├── README.md                     # 首页：按 persona 的路径导览（取代现在的段落软叙述）
   ├── getting-started/  01 快速上手 / 02 核心概念 / 03 生命周期
   ├── guides/           05 验证体系 / 06 调度治理 / 07 保障机制 / 08 Dashboard / 16 界面批注
   ├── reference/        04 CLI 参考（含 fenix-ui-debug） / 09 配置参考 / 10 文件地图 / 11 日志
   ├── runbooks/         13 更新排障 / 15 dsh 通道手册 / FAQ 12 故障排查（现象→根因→处置）
   ├── integrations/（新增）  dsh-harness、git 平台、未来 MCP 等
   └── install.md（收编） 部署手册入册，帮助中心可达
   ```

   分组判据=读者任务（学会/操作/查阅/排障），与知识真相源的「能力域」分组互为两态：help 面向人类读者，knowledge 面向机器与维护者，两边用同一张能力清单交叉引用。
2. **重叠双写收敛**：06/07 合并为「治理与保障」一章两节（原理+数值同节呈现，消灭冷却期双写）；02 的 Provider 隔离节收缩为概念描述 + 指向 09 的链接，键名与路径只在 09 出现一次；10↔11 边界从口头约定升级为两篇开头互列「本篇管什么/不管什么」。
3. **深浅再平衡**：09-config 按「常用键速查 → 全键参考 → 合并规则」拆节（甚至拆页），14-knowledge-atlas 扩到与 13/15 同级（74 行对「真相源子系统」这种核心机制太薄）；09:301 式多主题段落拆分。
4. **每篇文档加元信息头**：`> 最后更新：YYYY-MM-DD ｜ 适用版本：≥ vX.Y`，由 CI 在文档变更时提醒（见 P2-3）。

### P2 覆盖补全与体验（按缺口逐项立项）

1. **新增四个章节**（按优先序）：
   - 安全与隐私：Dashboard 认证面、token/凭据管理、`/api/*` 鉴权矩阵、数据落盘位置与敏感面、威胁边界。
   - API 参考：把散落的 `/api/*` 端点整理成面向集成者的参考章（fenixd 后端已有 OpenAPI 能力的话直接生成）。
   - 升级与迁移：版本兼容、回滚、STATE 数据迁移，收编 install.md §12 与 13/FAQ 的散点。
   - 最佳实践：fast-track 适用判据、预算调优、验证场景编写建议、多项目治理模式。
2. **帮助中心体验**：小节 TOC（前端已有 heading slug 基础，增量小）；关键词搜索（中文分词可用前端倒排最小实现）；上/下一篇导航；文档反馈组件（👍/👎 + 一句话输入，落盘到 `.fenix/` 告警面或 knowledge `_inbox/`）。
3. **文档维护机械化（与 P0-3 同一测试框架扩展）**：
   - 断链检查：文档间 `.md` 链接 + 锚点 + 图片引用全量校验（现在靠人工，13 号已证伪）。
   - 双写检测：同一数值口径（如告警冷却期）出现在多篇时告警——对齐 fenixd「单一真相源」哲学。
   - 知识页↔代码一致性：`HELP_DOC_ORDER`、帮助中心机制描述等在 `spec/knowledge/domains/docs-help/` 与代码间的漂移检查。
   - changelog：`docs/help/CHANGELOG.md` 或复用 release notes，文档重大变更记录一行。
4. **LLM 通道（fenix 特色机会）**：生成 `docs/help/llms.txt`（目录索引）+ 每篇 `.md` 端点（帮助中心后端 `GET /api/help/doc` 已返回 markdown 原文，补一个静态 llms.txt 即可）；进一步可做「按角色裁剪的 agent 文档视图」——如 `/fenix-new` 执行时只注入入门+概念裁剪集。这直接复用 fenixd「文件即状态/文档即接口」的哲学，且与 14-knowledge-atlas 的 index-first 消费纪律同构。
5. **双语**：Dashboard 已有 zh/en 双语与 en 目录回退机制，文档最低限度做「导航与关键操作词双语」，完整双语列入远期（对标 Devin 8 语言，fenix 短期不必）。

## 4. 明确不建议做的

- **不换文档平台**（Docusaurus/Mintlify 迁移）：帮助中心「实时读盘、无构建」是 fenix「文件即状态」哲学的正确延伸，迁移反而制造双真相源。对标平台用 Mintlify 是商业站选择，fenix 的成本结构不适合。
- **不做完整 i18n 与多人协作编辑**：用户面与维护成本不匹配，P2-5 的最小双语已覆盖主要场景。
- **不追「Ask AI」问答组件**：fenix 的目标用户本来就跑在 agent 会话里，P2-4 的 llms.txt + agent 裁剪视图是同需求的原生解法，比嵌入 Kapa.ai 类外部服务更贴合。

## 5. 落地路线

| 期 | 内容 | 立项建议 |
|----|------|---------|
| P0（本周） | 图片服务、断链修复、HELP_DOC_ORDER 注册守卫、README 过时点清零 | 一个小 SPEC 收口（fast-track 可覆盖） |
| P1（1-2 周） | IA 重组 + 双写收敛 + 深浅平衡 + 元信息头 | 一个正式 SPEC，动 HELP_DOC_ORDER 与文档迁移，需迁移说明 |
| P2（按需） | 四新章、帮助中心体验、docs lint CI、llms.txt、双语导航 | 按 §3-P2 清单逐项立项，每项可 fast-track |

验收标准（全部可机械化断言）：帮助中心无裂图无死链；`HELP_DOC_ORDER` 与目录强一致；断链/锚点/图片 CI 全绿；06/07/02/09 无双写（检测器零告警）；每篇有元信息头；llms.txt 可被 `curl` 取到且覆盖 100% 文档。

## 6. 审计证据附录

- 结构与排序漂移：`docs/help/README.md:9-27`、`core/dashboard/server.py:83-100`、`core/dashboard/routes/help_routes.py:105-106`、`spec/knowledge/domains/docs-help/help-center.md:22`
- 交付破损：`docs/help/16-prototype-annotation.md:22,28,34,38,106,121`、`docs/help/13-self-update.md:5,220`、`core/dashboard/server.py:80`
- 双写与重叠：`docs/help/06-governance.md:275`、`07-safeguards.md:140`、`02-concepts.md:125-168`、`09-config.md:146,177,301`
- 维护机制：`.github/workflows/`（仅 release.yml、windows-integration.yml）、`scripts/`（format_code.sh、package.sh、verify-bug-repair-drive-engine.py）、`tests/test_dashboard_help_api.py`（14 用例，仅 API 行为）
- 帮助中心机制：`core/dashboard/routes/help_routes.py:22-65,110-155,126-128`、`core/dashboard/static/src/pages/help/index.tsx:61-76,99-119,191-237,303-334,554,561-594,613-633`
