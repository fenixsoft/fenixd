# 验证报告：add-locale-driven-artifacts-and-titles

> ⚠️ 本报告由框架于 2026-12-16T08:41:15Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-16T08:41:09.772807+00:00+run-result@mtime1797410474275267771

## 结论：✅ 通过（verified）

**状态：verified — 16/16 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 16/16 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 16 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 5.87M |
| 本链增量 Token（输出） | 0.07M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| cli-i18n-locale-section-catalog | i18n 消息目录含 prompt.locale_artifact_language 双语键（zh/en 各一条、内容不同、zh 含「产物语言」段标题并声明产物用中文、en 声明产物用 English），且 knowledge-distill 车道拼装出的提示词（build_distill_prompt，项目缺省 zh）末尾含「产物语言」段——任务 1.1/1.3 的直接功能面 | pass | 0/9 | - |
| cli-prompt-builder-lane-injection | prompt_builder 主车道注入：以桩 pm 构建 implementer 提示词（repo 项目缺省 zh → 末尾含产物语言段且声明中文；/tmp 夹具项目 general.locale=en → 提示词声明 English）——任务 1.2 的 _build_prompt 注入点与 locale 解析（缺省/英文两态） | pass | 0/4 | - |
| cli-prompt-scan-no-hardcoded-language | 提示词硬编码扫描：agents/*.md 全部文件与 core/agent_runner/prompt_builder.py 中不存在「必须用中文」「中文描述」「非空中文说明」三类限定产物语言的表述（spec specs/locale-artifact-language 提示词不得硬编码产物语言 Scenario: 提示词扫描；title/title_en 字段说明不在扫描串内） | pass | 0/2 | - |
| cli-read-spec-titles-bilingual | 读侧 read_spec_titles /tmp 夹具功能面：双字段返回、仅 title 时 title_en 为 null、归档回退（archive_dirs 映射）返回双语原值、非法 spec 名容错不抛、read_spec_title 薄包装与 dual.title 同值——任务 3.1/3.4 | pass | 0/8 | - |
| cli-promotion-lint-title-en | 晋升 lint 策略 /tmp 夹具：仅 title → 0 违规且出现 title_en 缺失告警（logging WARNING）；title+title_en → 0 违规且无告警；无 title → 1 违规且处方文案不含旧锚「5-25字中文标题」（语言中立）并指引补齐 title_en——任务 5.3/D5 | pass | 0/8 | - |
| cli-evolution-title-en-mapping | evolution 落盘映射：spec_yaml_text 三形态（title_cn+title_en / 仅 title_cn / 仅 title_en）分别产出 title 与 title_en 行、仅 title 行、仅 title_en 行（缺失侧不落行）——任务 5.2 的映射单源 | pass | 0/7 | - |
| cli-unit-tests-locale-and-titles | SPEC 同批新增/改动的单测面全绿：test_locale_artifact_language.py（全车道注入与顺序）、test_spec_bilingual_titles.py（双字段读取/API 键不缺位/evolution 三形态）、test_title_promotion_gate.py（新处方文案）、四个 prompt contract 测试（锚点语言中立化）——tasks 1.4/2.4/3.4/5.4 | pass | 0/2 | - |
| api-specs-list-title-en-key | /api/specs 列表项键不缺位：每个条目同时含 title 与 title_en 两键（string\|null）——specs/spec-chinese-title 读侧归档回退与 API 透传 Requirement | pass | 0/2 | - |
| api-spec-detail-bilingual | /api/specs/<spec> 详情透传双字段：add-locale-driven-artifacts-and-titles 返回 title=产物语言与 SPEC 标题跟随项目 locale、title_en=Locale-driven artifact language and bilingual SPEC titles（值取自该 SPEC .spec.yaml 实际存储），且两键不缺位 | pass | 0/4 | - |
| web-title-zh-list-desktop | 中文界面列表桌面表格：目标 SPEC 行副标题（.spec-title-sub）显示中文 title；对照行 add-iv-workstation-flavors（无 title_en 存量，列表首屏 rank 4）同样显示中文标题。路由出处 core/dashboard/static/config/routes.ts:51（/projects/:name） | pass | 0/4 | - |
| web-title-en-list-desktop | 英文界面列表桌面表格：目标 SPEC 副标题显示英文 title_en（Locale-driven artifact language and bilingual SPEC titles）；无 title_en 的存量 SPEC（对照行 add-iv-workstation-flavors，首屏 rank 4）回退显示中文 title（三级容错链）。路由出处 core/dashboard/static/config/routes.ts:51 | pass | 0/4 | - |
| web-title-zh-detail | 中文界面详情页：页题块（page-title-bar-title）主行 spec name + 副行显示中文 title。路由出处 core/dashboard/static/config/routes.ts:47 与 pages/projects/specRowClick.ts:28（specDetailPath /projects/:name/:spec） | pass | 0/4 | - |
| web-title-en-detail | 英文界面详情页：页题块副行显示英文 title_en（detail.title 经 pickSpecTitle 按 locale 选择）。路由出处 core/dashboard/static/config/routes.ts:47 与 pages/projects/specRowClick.ts:28 | pass | 0/4 | - |
| web-title-search-cross-language | 名称搜索命中另一语言标题：中文界面以英文关键字「bilingual」（仅在 title_en 中出现，spec name 与中文 title 均不含）搜索，目标 SPEC 保留在结果中、未命中行被过滤。搜索匹配文本含两种标题（list.tsx makeBasePredicate → specKeywordHit 单源）。路由出处 core/dashboard/static/config/routes.ts:51 | pass | 0/3 | - |
| web-title-mobile-card | 移动端卡片流（390×844）中文界面：spec-mobile-card 内标题次行（.spec-card-cn）显示中文 title——列表页第二渲染点统一走 pickSpecTitle。路由出处 core/dashboard/static/config/routes.ts:51 | pass | 0/3 | - |
| web-title-en-list-mobile | 移动端卡片流（390×844）英文界面：spec-mobile-card 标题次行显示英文 title_en（移动卡片分支同样按界面语言选标题）。路由出处 core/dashboard/static/config/routes.ts:51 | pass | 0/3 | - |

## 本轮场景集变更

当前稳定场景集共 16 个（第 1 轮）。

- 首轮写入 16 个场景

