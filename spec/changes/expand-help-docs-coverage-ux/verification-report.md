# 验证报告：expand-help-docs-coverage-ux

> ⚠️ 本报告由框架于 2026-12-03T06:54:19Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-03T06:54:13.269512+00:00+run-result@mtime1796280857809781416

## 结论：✅ 通过（verified）

**状态：verified — 24/24 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 24/24 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 24 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 14.02M |
| 本链增量 Token（输出） | 0.25M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| docs-new-chapters-present-and-crosslinked | 四新章（17安全与隐私/18API参考/19升级与迁移/20最佳实践）与 CHANGELOG.md、llms.txt 落盘在场；四章与既有篇目互链齐全（17↔07、18↔04、19↔install/12/13、20↔02/14）；CHANGELOG 一行式条目按日期倒序且含影响篇目；README 目录表登记四章与 CHANGELOG | pass | 0/4 | - |
| docs-api-reference-matches-routes | 18-api-reference.md 的端点清单与 core/dashboard/routes/ 路由注册逐条比对：每个注册 API 路由在文档中存在条目 | pass | 0/2 | - |
| help-registry-guard-new-docs-registered | HELP_DOC_ORDER 登记四章与 CHANGELOG 后注册守卫测试双向一致（漏登/幽灵/重复即失败），pytest tests/test_help_doc_registry.py 全绿 | pass | 0/6 | - |
| docs-lint-standalone-clean-run | docs_lint.py 独立运行五项检查（相对链接/锚点 slug/图片在场/哨兵双写/知识页↔代码符号）在当前树上零违规，退出码 0 | pass | 0/1 | - |
| docs-lint-pytest-gate-selfverified | tests/test_docs_lint.py 全绿：检查器包装为 pytest full-suite 门用例，且用 tmp 构造断链/双写/覆盖缺失用例自证检查器有效（拦得住坏、放得过好） | pass | 0/2 | - |
| llms-txt-generate-and-check-consistent | gen_llms_txt.py 生成模式重写 docs/help/llms.txt 覆盖文档全集（含四新章），--check 模式校验一致零差异退出码 0 | pass | 0/6 | - |
| help-feedback-endpoint-contract | 反馈端点契约：有效载荷 200；缺 verdict、doc 不在清单、comment 超 500 字符三类无效载荷均 400 | pass | 0/4 | - |
| help-new-chapters-in-menu-and-openable | 帮助中心左侧目录出现四新章条目（17/20 指南、18 参考、19 运维手册）并可点击打开渲染（umi hash 路由，navigate #/help?doc= 出处 app.tsx:360 /help 路由）。真实选择器契约：目录容器 .help-menu-sections（index.tsx:398），正文 h1:has-text（react-markdown 渲染，源码无 data-testid 契约）。 | pass | 0/7 | - |
| help-toc-render-jump-highlight | 打开长文档（guides/07-governance-safeguards.md，h2：保障机制/调度治理规则）小节目录渲染全部小节；点击目录项平滑滚动到对应小节且标题带锚点 id；滚动后当前小节目录项呈高亮态。真实机制契约：TOC 链接为 a[title=<小节标题>]（index.tsx:692），active 高亮为内联样式 border-left 着色（index.tsx:689，无 class/data-active）。 | pass | 0/6 | - |
| help-search-chinese-keyword | 站内搜索中文词「冷却期」（docs/help/runbooks/12-faq.md:21 与 guides/07-governance-safeguards.md:89 正文实证）返回命中文档+摘录。纯前端内存倒排零后端端点；断言面为结果面板态（点击直达行为拆至 help-search-chinese-open-result）。真实选择器契约：搜索框 input[placeholder*=搜索帮助文档]（zh 词条 index.tsx:597），结果面板 .ant-card 浮层、命中文档标题链接 a:has-text（index.tsx:612-634）。 | pass | 0/6 | - |
| help-search-english-word | 站内搜索英文词 daemon（docs/help/getting-started/02-concepts.md 独立成词实证）按英文词边界命中并列出结果（\w+ 切词+词首前缀展开）。断言面为结果面板态（点击直达拆至 help-search-english-open-result）。真实选择器契约同中文搜索场景。 | pass | 0/4 | - |
| help-prev-next-navigation | 上下篇导航严格按 HELP_DOC_ORDER 动线（server.py:83）：打开 02-concepts 底部显示上一篇 01-quick-start（快速上手）与下一篇 03-lifecycle（生命周期与状态机）。本场景断言 02 号页脚相邻篇动线；点击切换与首/末篇边界拆至 help-prev-next-click-through / -boundary-first / -boundary-last。真实选择器契约：页脚导航为 a:has-text（上一篇/下一篇 label + 文档标题，index.tsx:726-745，无 href/data-testid）。 | pass | 0/6 | - |
| help-feedback-ui-submit | 阅读区底部反馈入口完整流：选「有用」+填文字说明提交，经 POST /api/help/feedback 落盘且前端呈现提交成功态「感谢反馈！」（zh 词条 help.index.feedbackSuccess）。真实选择器契约：antd 按钮 button:has-text（有用/提交反馈，index.tsx:796-826），文字框 textarea[placeholder*=哪里讲清楚了]（index.tsx:821），成功态为整卡替换渲染（done 分支 index.tsx:788-791）；表单控件可见性拆至 help-feedback-form-controls。 | pass | 0/3 | - |
| help-bilingual-english-interface | 导航双语最小集：seed 语言偏好 en-US 后帮助页组标题与界面操作词显示英文（组标题 en 词条 Guides/Reference/Runbooks en-US.ts:241-243），正文内容不翻译保持中文、无空白占位。seed 双键：fenix.locale=en-US（utils/localePreference.ts:35 裸字符串存储）+ umi_locale=en-US（umi 内建键），seed 须在 navigate 之后执行。真实选择器契约：组标题 .help-menu-sections，正文 h1:has-text（README 一级标题），搜索框 input.ant-input（帮助页唯一文本输入框，locale 无关）。 | pass | 0/7 | - |
| help-regression-doc-switch-url-image | 帮助中心既有功能回归（切文档半场）：navigate 直达 16 号后切换 09-config，正文随切换渲染且目录当前项 aria-current='page' 高亮（URL 同步与选中态回归；umi hash 路由 URL）。真实选择器契约：h1:has-text（react-markdown h1）、.help-menu li[aria-current='page']（index.tsx:406-407，restructure 轮已验证）。16 号正文与图片渲染拆至 help-regression-16-doc-render-images（断言仅终态生效，拆分后各自可评）。 | pass | 0/5 | - |
| help-search-chinese-open-result | 站内搜索点击直达（中文词「冷却期」结果面板态的下半场）：点击结果面板命中文档标题链接打开 07 号，正文含查询词（断言仅终态生效，与 help-search-chinese-keyword 结果面板态拆分）。真实选择器契约同搜索场景（.ant-card a:has-text / h1:has-text）。 | pass | 0/3 | - |
| help-search-english-open-result | 站内搜索点击直达（英文词 daemon 结果面板态的下半场）：点击 02 号标题链接打开对应文档正文渲染。真实选择器契约同搜索场景。 | pass | 0/2 | - |
| help-prev-next-click-through | 上下篇点击切换（02 号页脚动线的下半场）：点击「下一篇」切换渲染 03 号，且 03 号页脚上一篇回指 02（动线双向一致）。真实选择器契约：a:has-text（label+标题，index.tsx:726-745）。 | pass | 0/4 | - |
| help-prev-next-boundary-first | 上下篇动线首篇边界：打开动线首篇 README.md 仅显示下一篇（01-quick-start）无上一篇（PrevNextNav idx=0 prev=null 渲染占位 div，index.tsx:720-724）。断言仅终态生效故独立成场景。 | pass | 0/4 | - |
| help-prev-next-boundary-last | 上下篇动线末篇边界：打开动线末篇 CHANGELOG.md（HELP_DOC_ORDER 末位附录）仅显示上一篇（install.md）无下一篇。断言仅终态生效故独立成场景。 | pass | 0/4 | - |
| help-feedback-form-controls | 反馈表单控件态（提交流的上半场）：选「有用」后文字框与「提交反馈」按钮出现、可用且不被遮挡（FeedbackBar verdict 分支 index.tsx:813-830）。提交成功态由 help-feedback-ui-submit 全流程场景覆盖（done 分支整卡替换渲染，表单态断言须在提交前终态评估）。 | pass | 0/6 | - |
| help-regression-16-doc-render-images | 帮助中心既有功能回归（16 号半场）：navigate 直达 ?doc=guides/16-prototype-annotation.md 渲染该文档且正文图片经 /api/help/image 端点伺服可见（6 处截图引用）。断言仅终态生效，从 help-regression-doc-switch-url-image 拆出后本场景终态即 16 号，图片断言可评（restructure 轮同选择器已验证：img[alt=…][src*=]）。 | pass | 0/6 | - |
| llms-txt-check-blocks-drift | --check 拦截漂移：临时放置未收录文档后 --check 非零退出且差异输出列出该文档路径，探针文档清理复原 | pass | 0/2 | - |
| help-feedback-persisted-jsonl | 反馈端点落盘契约：POST /api/help/feedback 提交后 FRAMEWORK_ROOT/.fenix/help_feedback.jsonl 新增一行，含 doc 相对路径、verdict、可选文字、时间戳四字段（依赖 help-feedback-endpoint-contract 先行提交）。落盘位置为 serving 实例项目根（help_routes.py:287 _server_mod.FRAMEWORK_ROOT/.fenix/，本轮 serving 根=/root/fenix-harness），非 cli 探针 cwd（验证快照）——探针按两候选路径检索。 | pass | 0/4 | - |

## 本轮场景集变更

当前稳定场景集共 24 个（第 1 轮）。

- 首轮写入 24 个场景

