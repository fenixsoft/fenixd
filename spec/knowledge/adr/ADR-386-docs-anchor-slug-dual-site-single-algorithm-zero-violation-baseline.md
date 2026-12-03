# ADR-386：docs 锚点 slug 算法双端同源，一致性由 lint 零违规基线回归兜底

date: 2026-12-03
status: accepted

## Context

帮助文档的锚点引用（`doc.md#小节`）存在两个独立消费方：docs lint 检查器要解析链接中的 `#锚点` 是否指向真实标题（防断链），帮助中心前端渲染管线要为标题生成 heading id（TOC 跳转与页内锚点落地）。GitHub 风格 slug 算法（小写化、去标点、空白转连字符、CJK 保留、重复标题序号）若两端各自实现，任何一侧的独立演进都会让另一侧失真——lint 产生假红/假绿，前端锚点落地错位。候选方案中共享一份实现不可行：lint 是 Python 脚本、前端是 TypeScript，跨语言共享代码的构建复杂度远超收益。

## Decision

lint 侧（`scripts/docs_lint.py` 的 github_slug）与前端（`core/dashboard/static/src/pages/help/helpUtils.ts` 的 githubSlug）各自实现同一套 GitHub 风格 slug 算法，算法行为逐字对齐（含重复标题去重计数覆盖全部层级标题、围栏/缩进代码块豁免）；两端一致性不靠共享代码，而靠「lint 对全库零违规」基线回归兜底——lint 先对当前全库跑出零违规作为上线基线，此后任何一侧 slug 行为偏离都会使既有锚点检查立即失败。前端标题提取与 slug 生成收敛单一 utils 模块，渲染管线 heading id、TOC、lint 三方共用同一约定。

## Consequences

- 断链检查与前端锚点落地天然同口径，两侧可独立演进而不失真；漂移由 full-suite 门当场拦截，不需要跨语言构建基建。
- 代价：算法演进（如 slug 规则调整）必须两端同改同验，单侧改动会被零违规基线立即挡下；这是有意的棘轮——保护存量 `doc.md#锚点` 引用不被静默破坏。
- 后续新增 slug 消费方（文档生成器、外部索引等）必须复用同一算法约定，不得引入第三套实现。
