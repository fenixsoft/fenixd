## Context

帮助中心（Dashboard 侧栏）后端实时读盘渲染 docs/help/ 下 markdown（core/dashboard/routes/help_routes.py + 前端 core/dashboard/static/src/pages/help/index.tsx），前端为 react-markdown 全文渲染，无图片处理。现状四处 P0 级破损见 proposal §Why。约束：

- 后端为 Python 标准库 http.server 路由风格，无静态目录挂载机制，既有文档端点走「查询参数 + 白名单 + resolve 归属校验」形态（help_routes.py:110-155）。
- docs/help/ 契约由知识页 spec/knowledge/domains/docs-help/ 治理：相对链接目标必须存在于 docs/help/；反偏差纪律（修正单元=句子/表格行替换、数值以代码锚点为准、不改标题防锚点断裂）。
- `.fenix/config.template.yaml` 为 git 入库模板（fenix-init 新项目复制源）；docs/help/09-config.md:586-599 已逐项澄清其与代码缺省的 5 处漂移。
- 本 SPEC 为 P0，后续 P1（IA 分组重组）、P2（覆盖与体验）已规划依赖链：P1 depend_on 本 SPEC，P2 depend_on P1。

## Goals / Non-Goals

**Goals:**
- 修复全部用户可见交付破损：6 张裂图、2 条断链、动线漏登
- 建立防复发机制：HELP_DOC_ORDER 注册守卫（未登记=测试失败）
- 清零自认过时注记，模板注释与代码缺省对齐（不改变任何运行时行为）

**Non-Goals:**
- 不做 IA 分组/目录重构/install.md 收编（P1）
- 不做小节 TOC、搜索、上下篇、反馈组件、docs lint、llms.txt（P2）
- 不修改任何代码缺省值或模板运行时值
- 不处理 09-config.md:586-599 之外的漂移（该表即 P0 范围清单）

## Decisions

- **D1 图片端点形态：查询参数式 `GET /api/help/image?name=…`，与文档端点同构**。不引入静态目录挂载（Alternatives: FastAPI StaticFiles / 独立静态服务——均改变部署形态，超出 P0 止损必要性）。白名单字符类含 `/` 仅允许 images/ 一层子目录 + `resolve().is_relative_to` 双保险：`..` 穿越字符全在字符类内但 resolve 归属校验拦截（与文档端点同强度），测试覆盖穿越用例证明。
- **D2 前端 img 锚定 docs/help 根目录**。P0 文档平铺，相对 src（`images/…`）锚定根即锚定所在目录；实现留注释声明该锚定假设——P1 分组后需改为锚定当前文档所在目录（P1 已 depend_on 本 SPEC，迁移责任已声明）。
- **D3 排序兜底保留，一致性交给守卫**。help_routes.py:105-106 的 fail-open 容错保留（避免未登记文档在帮助中心消失——显示可用性优先），「兜底不可达」由守卫测试在 CI 证明，而非删除容错代码。Alternatives: 删兜底改为 500——把显示层问题升级为故障，不可取。
- **D4 断链修复为过渡形态**。13 号两条 `../install.md` 改为指向 docs/help/README.md 的相对链接 + 文字注明完整部署手册位于仓库 docs/install.md（942 行）。install.md（942 行）收编进帮助文档集是结构性工作，归 P1；P0 只消除契约违规。
- **D5 过时点清零只修注释不改值**。`.fenix/config.template.yaml` 修正误导注释（impl_run_budget 注释称缺省 4→实为 6、max_turns 400→300、daily_run_limit 300→50，锚点 09-config.md:586-599）；`admin.shutdown_drain_seconds: 0` 为 fenix-init 新项目开箱快速停机的**有意配置**（09:596），保留值、注释明确代码缺省 1800；顶层 timeout_supervision 注释明确其回退开关语义。改值会改变新项目运行时行为，超出「文档修复」范畴。随后收口 09 漂移表（已修行移除）与 README.md:29 注记；根 README.md 全文检索过时断言按反偏差纪律修正。

## Risks / Trade-offs

- [图片端点被滥用读任意文件] → 扩展名白名单 + 字符类 + resolve 归属三重约束，与文档端点同强度；穿越用例进测试
- [MIME 枚举遗漏新格式] → 显式枚举 6 种，未知扩展名 400 而非猜测 Content-Type
- [守卫按平铺目录断言，P1 分组后失效] → P1 depend_on 本 SPEC，分组迁移时同步升级守卫为递归 `**/*.md` + 组内路径清单；本 SPEC 守卫内注释声明该演进点
- [模板注释修正与 09 漂移表收口不同步造成新矛盾] → 4.1/4.2 同一任务序列内完成并互相引用核对
