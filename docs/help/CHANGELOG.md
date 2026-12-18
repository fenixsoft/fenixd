# 帮助文档变更记录

> 最后更新：2026-12-18 ｜ 适用版本：≥ v0.2.31

本文件按日期登记帮助文档集影响读者行为或口径的重大变更。记录范围是一篇文档新增/退役、阅读动线与目录结构变化、内容口径的实质性修订：一行式条目（日期 + 一句话变更 + 影响篇目），最新在上；日常小修（错别字、链接微调）不在此登记。帮助中心总目录见 [README](README.md)。

## 2026-12-18

- [测试工位](guides/21-playgroup-workstation.md) 从 Windows 单形态改写为全部工位形态（windows / windows-ssh / linux-ssh / android）：形态对照表、各形态的命令面与实况观看、集成验证的形态选择与未就绪处置；[Dashboard 操作手册](guides/08-dashboard.md) 与 [API 参考](reference/18-api-reference.md) 的工位小节同步更名。
- 新增 `/fenix-docs` 命令作为帮助文档撰写入口（背景与取舍见 ADR-409；开工必读、交付清单、网站同步顺序）；CLI 操作手册登记该命令。

## 2026-12-17

- 帮助文档建立英文版覆盖层（`docs/help/en/`，33 篇 + 5 张英文 SVG 门面图），帮助中心跟随 Dashboard 界面语言自动切换（英文缺失时回落中文并提示）；此后新增/修订帮助文档须同批交付中英文两版，由 `docs_lint` 第⑧项机械守卫。

## 2026-12-16

- 帮助文档补齐 26 张 Dashboard 与原型批注截图（示例项目 bookmark-wall，英文界面、1920×1080，中英文版本共用）；原型批注器与界面调试 wrapper 新增 `lang` 语言参数。
- 帮助文档围栏代码块引入语法高亮（bash / powershell / yaml / json / markdown 等，随明暗主题切换），与项目首页文件查看同一套语言集与主题。
- 快速安装改为「自动安装（推荐，向 harness 发送一句安装指令）+ 手动安装」两部分，手动命令按步骤换行；帮助中心元信息行改为与标题同行右对齐，目录列四周留白对称。
- 全库标题规范化（H1 改名词短语、去冒号 / 箭头 / 第二人称 / 口语动词，H2 改任务式，侧栏与锚点同步）与文风去模板化（全角破折号、公式化开头与标签式模板句式清零，枚举型列表改表格）；`docs_lint` 新增第⑦项文风检查（S1–S9）作为回潮守卫；帮助页 Markdown 渲染接入共享层，与提示词面板同源。
- 部署手册 `install.md` 移出帮助文档集（它是面向代部署 agent 与运维的机器可读手册，已迁回仓库根 `docs/install.md`，还原为帮助文档改写前的内容）；帮助中心目录、阅读动线与 llms.txt 不再收录，人工快速安装请读 [快速安装](getting-started/22-install-quick.md)。
- 新增场景分组（`scenarios/`）、12 篇新文档（22–27、30–35）与手写语义 SVG 图目录（`diagrams/`）；安装流程拆出快速安装篇（`getting-started/22-install-quick.md`）；新增读者身份写作契约与 `docs_lint` 第⑥项可读性检查；影响全部篇目、目录与索引。

## 2026-12-04

- 新增 [Windows 测试工位](guides/21-playgroup-workstation.md)（可选 fenixd-playgroup 工位的探测语义、skill 消费方式、Dashboard 面板与软链注册）；[Dashboard 操作手册](guides/08-dashboard.md) 概览页增补条件面板小节，[API 参考](reference/18-api-reference.md) 登记工位只读 API 三端点；影响 README 目录表与阅读动线（HELP_DOC_ORDER 同步登记）。

## 2026-12-03

- 帮助文档体系完成三步改造总览收束：P0 止损（裂图断链修复 + 图片伺服端点）→ P1 结构重组（四组分组 IA + 元信息头 + 重叠内容单源）→ P2 覆盖与防劣化（本条收口）；影响全部篇目。
- 新增四章补齐对标平台标配覆盖：[安全与隐私](guides/17-safety-privacy.md)、[API 参考](reference/18-api-reference.md)、[升级与迁移](runbooks/19-upgrade-migration.md)（吸收部署手册 §12 与 FAQ、更新排障中升级散点）、[最佳实践](guides/20-best-practices.md)；影响 17/18/19/20 号新篇与 07/04/02/14/README/CHANGELOG 互链落点。
- 新增 [变更记录](CHANGELOG.md)（本文件）与 agent 可读文档索引 [llms.txt](llms.txt)；阅读动线与帮助中心目录同步登记新篇。
- 帮助中心体验升级：小节目录（TOC）、站内搜索、上下篇导航、文档反馈通道、导航界面双语；影响帮助中心页面交互方式，文档内容不变。
