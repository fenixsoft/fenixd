# ADR-404：五类门面图手写语义 SVG + 帮助页运行时窄路径内联

date: 2026-12-16
status: accepted

## Context

帮助文档的门面图（架构 / 流程 / 状态 / 拓扑 / 流水线）此前一律用 Mermaid 自动布局：布局由节点和边推导，作者放弃构图控制——既有架构图靠不可见边把盒子凑成网格、子图标题 CJK 裁切，「可视化表格」传达零关系。换载体有几个被否决的选项：`<img src=x.svg>` 是不透明文档，页面 CSS 够不到图内，无法随明暗主题变化；fenix 帮助中心「文件即状态、实时读盘、无构建」（ADR-072 延伸），引入构建期处理（如 Astro rehype 插件）违背该哲学；rehype-raw 放行内联 HTML 会放开整篇文档的原始 HTML 面，XSS 面放大。

## Decision

架构 / 流程 / 状态 / 拓扑 / 流水线五类门面图以**手写语义 SVG** 承载于 `docs/help/diagrams/`：零颜色与字体字面量、只含语义类名词表（`.fd-*`）、坐标手放、根元素带无障碍属性、Markdown 引用的 alt 写成图的完整散文版。样式由 `help.css` 的 `.fenix-diagram` 词表承载，颜色全部经 CSS 变量取 antd token，随明暗主题切换。渲染走前端 `img` 组件的**运行时窄路径内联**：仅对解析后落在 `diagrams/` 的 `.svg` 引用经图片端点取回文本，`DOMParser` 白名单净化（剥 script/foreignObject/iframe/image/a/style、on* 属性、非 `#` 的 href）后以内联 `<svg>` 移植；其余图片与全部文档 HTML 面维持既有渲染不变；失败回退 `<img>` 不白屏。时序图（交互序列、消息往返）继续用 mermaid 围栏；禁 ASCII 字符画。

## Consequences

图作者承担排版责任（手工坐标与 CJK 宽度留白），无自动布局兜底；新增门面图默认走 SVG 范式且须遵守零字面量与散文 alt 要求；`diagrams/` 成为内联白名单路径——扩展内联面（新目录、新语义类）必须同步净化词表与 node:test 守卫，不得绕过 `resolveDiagramSrc` 单点；「零颜色字面量」暂由 SPEC 场景与评审核对，图数量增长后再评估进 lint 第⑦项；该决策取代「图表一律 mermaid」的旧纪律。
