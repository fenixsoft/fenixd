<!-- knowledge: capability=spec-detail-quick-switch rev=3 sources=spec/archive/2026-09-09-add-v3-spec-quick-switch,spec/changes/add-dashboard-shell-first-loading -->

# SPEC 详情快速切换

SPEC 详情页标题区名称旁的下拉切换器，在项目内多个 SPEC 之间快速跳转。

## 现行规则

- SPEC 详情页头部标题区的 SPEC 名称旁**常驻**展示下拉箭头按钮（`▾` 一律渲染）：不依赖项目下是否存在其他 SPEC、不依赖下拉数据是否已加载（数据首次展开时才拉取，挂载期无从也无需判定）。
- 下拉数据复用既有 `GET /api/specs?project=` 接口，但 MUST 在下拉**首次展开时**才发起请求（详情页挂载期 MUST NOT 调用，守卫钉住 `getSpecs(` 不在 `useEffect` 体内）；展开时面板内 loading（局部小 Spin，可容忍 0.5–1s），响应后原地渲染列表。
- **按项目缓存（组件生命周期之外，模块级）**：SPA 会话期存活（`specSwitchCache.ts`：`getSpecSwitchCache` / `setSpecSwitchCache` / `isSpecSwitchCacheStale` 纯函数，TTL 30s）。展开时：命中且未过期 → 立即渲染缓存列表（无 loading、零请求）；命中但超过 30s → 先渲染缓存再同窗后台重校验、响应后原地更新（新建/归档 SPEC 最多 30s 后在下次展开时反映）；无缓存 → 面板 loading。MUST NOT 以 SSE 事件失效缓存（守 SSE 语义零改动边界）；失败不写缓存（下次展开重试）。
- 下拉面板以行卡形式列出 SPEC，每行展示 SPEC 名称与状态标签；状态标签与 SPEC 列表页使用同一状态语义（blockedPhaseMeta 三态）；执行模式列单源 ModeTag compact。面板不包含当前正在查看的 SPEC，过滤语义不变（排除当前 SPEC 与 `archived`）。
- 项目下除当前 SPEC 外无其他未归档 SPEC 时：面板内展示「无其他 SPEC」空态（intl `projects.detail.switch.empty`，zh/en 双登记；数据已到、集合为空的真实空态，不违反假空态红线），**箭头按钮保留**。
- 接口失败静默降级：面板内空列表（与「无其他 SPEC」空态共用渲染，不另加错误文案），箭头保留，SPEC 详情页主体功能不受影响。
- 选中某个 SPEC 后收起面板并跳转至该 SPEC 详情页（`/projects/:name/:spec`）；同实例切换不重挂载本组件，页面 `detail`/`error` 复位 null 骨架重现，B 数据落地后原位填充（A 的迟到响应被既有守卫丢弃）。

## 溯源

- 2026-09-09 add-v3-spec-quick-switch（spec/archive/2026-09-09-add-v3-spec-quick-switch） — 新增详情页名称旁下拉快速切换（排除当前 SPEC、状态标签同源 statusMeta、失败静默降级）
- 2026-12-18 add-dashboard-shell-first-loading（spec/changes/add-dashboard-shell-first-loading/） — 箭头改常驻（退役「有其他 SPEC 才展示」契约）、数据改首次展开按需拉取（挂载期 712KB 全量摘要退出 GIL 争用窗口）、按项目 30s 缓存 stale-while-revalidate、失败与「无其他 SPEC」共用面板内空态（箭头保留）
- 2026-12-19 add-dashboard-shell-first-loading（spec/changes/add-dashboard-shell-first-loading/） — 蒸馏定稿：规则段 SPEC 引用与变更叙述措辞清洗归位溯源段，规则内容不变
