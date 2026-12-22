---
name: fenix-docs
description: Use when the user wants to write, revise, translate, or add screenshots/diagrams to the Fenix help docs (docs/help/), or asks why the docs look the way they do, or needs the docs synced to the fenix-website. Invoked via /fenix-docs or whenever a task touches docs/help/** or its English overlay docs/help/en/**.
---

# Fenix Docs — 帮助文档撰写与同步

本 skill 是 `docs/help/` 帮助文档的**唯一写作入口**。它把 2026-12-16～18 对标 BMAD 后定下的裁决（文字、标点、语言表达、逻辑组织、图片、双语、网站同步）做成开工必读与交付清单。规则本体在知识页，机械守卫在 `scripts/docs_lint.py`；本 skill 只负责让 agent **在正确的时候读到它们，并按顺序做完**。

## 两条总原则（先于本文其余一切）

### 原则一：help 写给使用 Fenix 框架进行开发的用户，`spec/knowledge` 写给 Fenix 框架的维护者和 agent

这是整套文档工作的根，其余规则都由它推出。两套文档回答不同的问题、用不同的词汇、面向不同的读者：

| | `docs/help/`（帮助文档） | `spec/knowledge/`（知识真相源） |
|---|---|---|
| 读者 | 用 Fenix 开发的用户：提需求、看进度、做审批、排故障的人 | 框架维护者与 agent：改代码、查机制、做排查的 |
| 回答 | 我看到什么、该做什么、为什么这样设计 | 实现在哪、怎么校验、何时引入、历史怎么演变 |
| 词汇 | 命令、配置键、文件路径、状态名、Agent 名、Dashboard 界面名 | 源码符号、源码路径、行号锚、私有字段、内部 SPEC slug、日志原文、实现史 |
| 篇幅取向 | 用户可感知的机制与数值口径，来源细节链接出去 | 完整规则、代码锚点、溯源叙事 |

**判断一句话该放哪**：读者需要在 Dashboard 或终端里**看见并操作**的，进 help；只有改框架代码的人才需要知道的，进知识页。help 里出现源码符号、源码路径、行号、`add-xxx-yyy` 形态的 SPEC slug、日志原文、实现史（「已改为…不再…」「N 个调用点收口」）、MUST/SHALL，就是放错了地方。改法不是删掉，而是**确认知识页已有承接**（没有就先补进对应业务域能力页），help 留一句用户视角描述加链接（写 `spec/knowledge/domains/<域>/<页>.md`，不带 `../../../`）。

**反向同样成立**：知识页是维护者视角，不要为了「可读」把 help 的教程式叙事搬进去；help 的教程、场景、选路线页型不进知识页。

**查阅面例外**：`docs/help/reference/` 与 `docs/install.md`（面向代部署 agent 的机器可读手册）对源码路径与私有符号豁免，因为它们本来就是查阅面。

### 原则二：改写，不追加

修订一篇文档时，**重写原文**使之符合当前契约；禁止在原文之后追加「补充段」「对用户意味着什么」「补充说明」来并列新旧两种写法。追加式叙事是本次重写中最先暴露的失败形态：治理篇重写时在每个小节末尾追加用户视角段而保留原文的源码级叙述，结果篇幅从 480 行涨到 576 行、读者仍要读两套叙事。

- 要改视角：把该小节**整段重写**为用户视角，原文的维护者细节下沉到知识页，不留并列。
- 要加机制：在它所属的小节里按既有结构**插入**，不在文末开「新增机制」汇总节（ADR-225：帮助中心的组织轴是使用场景，不是提交历史）。
- 要改口径：改原句，不写「此前为 X，现为 Y」；历史归知识页的「溯源」段与 `spec/archive/`。
- 新页型走新页：教程、场景、为什么页各自成篇，不塞进既有概念篇的末尾。
- 自检：改完后全文 grep「补充」「此外」「另外」「不再」「此前」「新增」，命中处逐条判断是叙事需要还是追加痕迹。

## 0. 何时使用

- 新增、重写、轻改任何 `docs/help/**.md`（含 `en/` 英文覆写层、`CHANGELOG.md`、`README.md` 目录）。
- 给文档加截图或 SVG 门面图；给 Dashboard 重拍截图。
- 把 Fenix Harness 文档变更同步到 fenix-website 网站（`dev.icyfenix.cn`）。
- 回答「为什么文档这样写 / 为什么 lint 报这条」。

不适用：仓库根 `README.md`（营销页，文风另论）、`spec/knowledge/`（写给维护者与 agent，见原则一，另一套契约）、`agents/*.md`（提示词，单语不翻）。

## 1. 开工前必读（按顺序，读完再动笔）

0. **读者分层契约**：`spec/knowledge/adr/ADR-403-help-user-knowledge-maintainer-reader-tiering.md`（原则一本体的出处；帮助文档为什么曾写成维护者视角、根因是什么）。
1. **背景与取舍**：`spec/knowledge/adr/ADR-409-help-docs-reader-split-style-bilingual-delivery.md`（为什么禁破折号、为什么截图英文、被否决的方案、网站同步顺序）。门面图载体见 ADR-404。
2. **规则本体**：`spec/knowledge/domains/docs-help/help-docs.md`（写作契约七类禁止形态与用户词汇、标题规范、文风判据 S1–S9、图片显示与裁切规则、双语交付纪律、元信息行、覆盖范围）。
3. **本次改哪篇**：`spec/knowledge/domains/docs-help/docs-map.md`（能力面→篇目映射；改机制时同步哪篇）。
4. **影响哪些机制**：`spec/knowledge/domains/docs-help/help-docs-mechanism-coverage.md`（覆盖面清单；重写时不能丢机制）。

读完后用一句话向用户复述：这篇写给谁、读完能回答什么、会动哪些锚点行。

## 2. 写作要点（速查；细则以知识页为准）

**读者**：按原则一判断每句话的去向。help 里不出现源码符号、源码路径、行号、内部 SPEC slug（`add-xxx-yyy`）、日志原文、实现史、MUST/SHALL；命令、配置键、文件路径、状态名、Agent 名是用户词汇，照常写。

**结构**：每篇首段 1–3 句客观陈述本页内容（不以「你」开头，不用「读完这篇，你能…」）；机制描述先「用户看到什么 / 该做什么」再「机制要点」，两者在同一段落内一体写成，不是先写机制再补一段用户视角；枚举型内容用表格而非粗体前导列表（每篇 ≤5 条）；「## 相关文档」收尾。修订既有篇按原则二整段重写，不追加。

**标题**：H1 名词短语，零冒号、箭头、第二人称、口语动词；H2 名词短语或「动词+宾语」；编号步骤用空格（「第 3 步 等待实现与验证」）；中英混排只限产品专名（SPEC / Agent / Dashboard / CLI / API / dsh / Windows）；示例应用名不进 H1。

**文字与标点**：中文全角标点；禁全角破折号「——」（改逗号、句号、括号或冒号；代码注释、对话示例、图 alt 同样禁）；不用「值得注意的是 / 需要强调 / 本质上 / 也就是说」填充语；不用反问句；避免「不是…而是…」；数字前缀名词（三类 / 四步）与三项并列按实际内容平铺，不凑数；句子长短自然，不刻意拆短。

**贯穿示例**：团队书签墙（一个内网页：提交链接 + 标题 + 标签、按标签筛选、重复链接拒绝；有页面与 HTTP 接口，规模恰为一个 fast-track SPEC）。每篇含 agent 对话示例的页面注明「agent 的提问与输出经过缩略，你的会话措辞会不同」。

**元信息行**：`> 最后更新：YYYY-MM-DD ｜ 适用版本：≥ v<仓库当前 tag>`（英文稿 `> Last updated: … ｜ Applies to: …`），日期取修订当日，版本全库一致。

## 3. 图片

**截图**（`docs/help/images/`）：一律**英文界面、1920×1080、DPR 1、Windows 字体**（headless Chromium 已固化 Segoe UI / 微软雅黑 / Consolas；用 `.history/bmad-docs-gap/wshot.sh` 同款配置：`playwright-cli` + `locale: en-US` + `viewport 1920×1080` + `deviceScaleFactor: 1`，截图前可执行点击动作）。示例 SPEC 以英文立项（项目 `general.locale: en`），agent 产物才是英文。裁切：应用页与原型页按内容包围盒裁、四周留 24px；Dashboard 页保留侧栏与标题栏，只裁内容区最后一行以下的空白、底部留 24px。文件名 `<篇号>-<内容>.png`。

**门面图**（`docs/help/diagrams/`）：架构 / 流程 / 状态 / 拓扑 / 流水线用手写语义 SVG：零颜色与字体字面量，只含 `.fd-*` 语义类名，坐标手放，根元素带 `class="fenix-diagram"`、`role="img"`、`<title>`、`<desc>`；英文版放 `diagrams/en/` 同名。时序图继续 Mermaid。

**引用与显示**：Markdown 里写 `![一句说明](../images/x.png)` 或 `![图的完整散文版](../diagrams/x.svg)`（英文稿多一级 `../../`）。帮助中心自动：显示宽度 ≤ 内容宽度 80%、居中；截图窄于 80% 按实际宽度；点击查看完整比例；每图下方居中图注，以「图-N」/「Figure N」开头（截图取 alt，SVG 取 `<title>`）；hover 不压暗。alt 要写成一句人话的说明（≥40 字，覆盖图中全部节点）。

**连续截图并排**：两张及以上截图各自独立成行且相邻（图与图之间只隔空行）时，帮助中心与网站自动把它们并排为一行 2–4 张缩略图库（点击看完整比例），避免截图连续垂直平铺；没有也不需要手工标记。想让两张截图各自独立展示，就在两图之间放一行文字。门面图（`diagrams/*.svg`）不进图库，门面图与截图相邻时各自独立展示。

## 4. 双语交付（强制）

新增或修订任何 `docs/help/**.md` **必须同批交付英文稿** `docs/help/en/<相同相对路径>.md`：ATX 标题数与层级一致、段落 / 表格行 / 列表项 / 代码块一一对应；行内代码、路径、键名、命令、数值逐字保留；链接相对写法一致、锚点按英文标题重算 GitHub slug；知识页链接同样写 `spec/knowledge/…`；截图共用，门面图用 `diagrams/en/`；对图的引用写「Figure N」。CHANGELOG 豁免。

**新增 / 重命名 / 重排文档后** MUST 依次：

```bash
python3 .fenix/bin/fenix_spec.py lint --change <name>   # 若经 SPEC 落地
python3 scripts/gen_llms_txt.py                          # 再生成 llms.txt
python3 scripts/gen_help_manifest.py                     # 再生成 manifest.json（网站目录单源）
python3 scripts/docs_lint.py                             # 八项零违规
python3 -m pytest tests/test_docs_lint.py tests/test_docs_claims.py tests/test_help_doc_registry.py -q
```

新文档还要登记到 `core/dashboard/server.py` 的 `HELP_DOC_ORDER`（阅读动线）与 `docs/help/README.md`「## 目录」分组表（docs-claims B1 锚点）。

## 5. 同步到网站（fenix-website）

网站 `dev.icyfenix.cn` 构建期从 **GitHub 的 Fenix Harness main** 整树复制 `docs/help`（含 `en/`、`diagrams/`、`images/`、`manifest.json`），目录与双语标题由 `manifest.json` 驱动，每篇渲染 `help/<slug>.html`（zh）与 `help/en/<slug>.html`（en）。因此：

1. **先推 Fenix Harness main**（网站拉到的是 origin，不是本地）。
2. 网站侧若只是消费文档（目录、双语页、图片），**不需要改网站代码**：推 website 任意提交或手动触发 Actions 即可重新构建。
3. 网站管线本身要改（新页型、新渲染能力）时，在 fenix-website 工程 `/fenix-new` 立项走它的闭环；本地验证用 `FENIX_HARNESS_SRC_URL=<本地 Fenix Harness 路径> python3 build_site.py`。
4. 预热清单含英文页；部署后看 `docs.html`（卡片双语）、`help/en/` 任一页、以及网站五页的 Dashboard 截图（同样英文界面 1080p，在 `specs/website-home-primary-pages/prototype/assets/dash-*.png`）。

**顺序错了会怎样**：先部署 website 而 Fenix Harness 未推，网站拉到旧树；若旧树与网站管线不匹配，`verify()` 会拦住、站点保持上一次成功部署（2026-12-17 实例）。

## 6. 交付前自检清单

- [ ] 每句话都按原则一判断过去向：用户要看见并操作的在 help，只有改框架的人才需要的在知识页（零源码符号 / 行号 / slug / 日志原文 / 实现史 / MUST，lint R1–R5 零违规；下沉的细节在知识页有承接）
- [ ] 修订既有篇是整段重写而非追加：grep「补充 / 此外 / 另外 / 不再 / 此前 / 新增」逐条判断；全文没有并列的新旧两套叙事
- [ ] 首段客观陈述；标题名词短语零口语；无「——」；粗体前导列表 ≤5；密度达标（lint S1–S9 零违规）
- [ ] 英文稿同批交付，标题数一致（lint ⑧）；锚点按英文标题重算
- [ ] 截图英文界面 1080p、裁切留 24px；SVG 零字面量；alt 一句人话
- [ ] 相邻截图该并排的已相邻（只隔空行）成缩略图库，该独立展示的两图之间有一行文字隔开；门面图不与截图混排成库
- [ ] 元信息行日期与版本全库一致；「## 相关文档」在场
- [ ] 机制覆盖面清单仍可检到（重写时）；docs-claims 锚点行只改措辞不改结构
- [ ] `gen_llms_txt.py` / `gen_help_manifest.py` 已再生成；`docs_lint.py` 与三组 pytest 全绿
- [ ] 需要上线：先推 Fenix Harness，再触发 website 构建；说明用户去 `dev.icyfenix.cn/docs.html` 看效果

## 7. 常见误判

- 「原文信息有价值，舍不得删，加一段用户视角的就行」：不行，这正是追加式叙事。价值不丢的办法是把维护者细节下沉到知识页，help 只留用户视角。
- 「这篇是 reference / install，为什么也按用户口径」：查阅面有豁免，但豁免的只是源码路径与私有符号；规范语言、行号锚、内部 slug、实现史在 help 任何篇都禁。
- 「反引号多是 AI 味」：不是。命令、键、路径、状态名是用户词汇；判据看长句率与硬禁清零。
- 「英文稿密度判据会误报」：查阅面（`reference/`、`runbooks/`、CHANGELOG）豁免按剥掉 `en/` 继承；S9 识别英文句号。
- 「`<img src=x.svg>` 更简单」：CSS 够不到图内，无法随主题；必须内联（ADR-404）。
- 「截图以后做英文版再重拍」：现在就拍英文，两种语言共用一套图。
