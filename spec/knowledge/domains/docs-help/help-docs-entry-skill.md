# 帮助文档撰写入口 skill

<!-- knowledge: capability=help-docs-entry-skill rev=1
     sources=spec/changes/docs-sync-gates -->

`/fenix-docs`（`skills/fenix-docs/SKILL.md`）是帮助文档的唯一写作入口：把 2026-12-16～18 对标 BMAD 后的裁决（文字、标点、语言表达、逻辑组织、图片、双语、网站同步）做成开工必读与交付清单，使后续 agent 不依赖会话记忆即可按同一标准写文档。

## 规则

- 两条总原则（SKILL 开篇，先于其余一切）：① **help 写给使用 Fenix 框架进行开发的用户，`spec/knowledge` 写给 Fenix 框架的维护者和 agent**——判断法是「读者需要在 Dashboard 或终端里看见并操作的进 help，只有改框架代码的人才需要的进知识页」；help 里出现源码符号 / 源码路径 / 行号 / 内部 SPEC slug / 日志原文 / 实现史 / MUST 即放错位置，改法是确认知识页有承接后 help 只留用户视角加链接；反向同样成立（教程、场景、选路线页型不进知识页）；`reference/` 与 `install.md` 为查阅面例外（豁免源码路径与私有符号，其余禁止项不豁免）。② **改写不追加**——修订即整段重写为当前契约，禁止并列新旧写法（治理篇首轮追加式重写 480→576 行为实证）；加机制在所属小节内插入、不开「新增机制」汇总节；改口径改原句、历史归溯源段；修订后 grep「补充 / 此外 / 另外 / 不再 / 此前 / 新增」逐条判断。
- 触发面：任何触碰 `docs/help/**.md`（含 `en/` 覆写层、README 目录、CHANGELOG）的任务、给文档加截图或门面图、把文档同步到 fenix-website、解释「文档为什么这样写 / lint 为什么报」；SKILL description 同时声明「whenever a task touches docs/help/**」以便 harness 自动命中。不适用仓库根 README（营销页）、`spec/knowledge/`（维护者契约）、`agents/*.md`（提示词单语不翻）。
- 开工前必读顺序（MUST 读完再动笔，并向用户一句话复述「写给谁 / 读完能回答什么 / 会动哪些锚点行」）：ADR-403（读者分层契约）→ ADR-409（背景与取舍）→ `help-docs.md`（规则本体）→ `docs-map.md`（改哪篇）→ `help-docs-mechanism-coverage.md`（不能丢哪些机制）。
- 交付清单（§6）：每句话按原则一判断过去向且下沉细节有承接、修订为整段重写而非追加、读者身份零违规（R1–R5）、文风零违规（S1–S9）、标题零口语、英文稿同批且标题数一致（lint ⑧）、截图英文界面 1080p 留 24px 边、SVG 零字面量、alt 一句人话、元信息行全库一致、机制覆盖面仍可检到、`scripts/gen_llms_txt.py` 与 `scripts/gen_help_manifest.py` 已再生成、`scripts/docs_lint.py` 与三组 pytest 全绿、上线须先推 Fenix Harness 再触发网站构建。
- 常见误判（§7）：反引号密度不是 AI 味判据（命令 / 键 / 路径是用户词汇）；英文稿密度判据经 `en/` 前缀继承查阅面豁免、S9 识别英文句号；`<img src=x.svg>` 不可替代内联（ADR-404）；截图现在就拍英文，两种语言共用。
- 安装面：安装器按目录自动发现 `skills/*/`（`install.sh` 遍历、`install.ps1` Get-ChildItem、dsh bundle 不硬编码名单），新增 skill 零改动即可分发；CLI 文档 `reference/04-cli.md` 与英文稿登记该命令。
- 守卫：`tests/test_docs_sync_prompts.py` 锁定 `/fenix-new` 起草义务条目与 implementer 帮助文档自检段的稳定短语——涉及帮助文档的 SPEC 须在 tasks 里指向 `/fenix-docs`；implementer 收工前须跑 `scripts/docs_lint.py` 且非零退出不得收工。

- 自身合规：SKILL.md 不受 docs_lint 管，但按自己的规则写：全角破折号只在「禁用」规则句与自检项里以被引用形态出现，正文零使用；章节为「两条总原则 → 何时使用 → 开工必读 → 速查 → 图片 → 双语 → 网站同步 → 自检 → 常见误判」，两条原则置于一切之前。

## 代码锚点

- skill 本体：`skills/fenix-docs/SKILL.md`
- 背景与取舍：`spec/knowledge/adr/ADR-409-help-docs-reader-split-style-bilingual-delivery.md`（ADR-403 读者分层、ADR-404 门面图）
- 规则本体：`spec/knowledge/domains/docs-help/help-docs.md`（写作契约、标题规范、文风判据 S1–S9、图片显示与裁切、双语交付纪律）
- 机械守卫：检查器单源 `scripts/docs_lint.py`（R1–R5 / S1–S9 / ⑧ 双语配对）、清单导出 `scripts/gen_help_manifest.py`（`--check`）、索引导出 `scripts/gen_llms_txt.py`（`--check`）
- 提示词接线：`skills/fenix-new/SKILL.md`（Docs Impact 起草义务）、`agents/implementer.md`（帮助文档自检）、`tests/test_docs_sync_prompts.py`（锚点守卫）
- 网站消费面：fenix-website 工程（`/mnt/docker-nvme/root/fenix-website`）的构建管线（manifest 驱动目录、`help/<slug>.html` + `help/en/<slug>.html`）与上游整树复制同步器，属另一仓库、本页只记路径文字

## 溯源

- 2026-12-18 用户指令「设计一个机制，让后续 agent 撰写新文档时能了解本会话讨论的背景与要求」 — 建页：ADR-409 固化取舍、`/fenix-docs` skill 承载流程与清单、CLI 文档与提示词守卫接线
- 2026-12-18 sources 合规修复（知识校验器整树体检） — marker sources 由知识内 ADR 路径改指真实交付 SPEC docs-sync-gates（本页守卫规则所述提示词接线与 `tests/test_docs_sync_prompts.py` 的交付轮）；ADR-409 参考保留于代码锚点段
