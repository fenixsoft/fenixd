# 任意 URL 界面调试批注环（fenix-ui-debug）

<!-- knowledge: capability=uidebug-annotation-loop rev=2
     sources=spec/knowledge/_inbox/done/2026-11-28-uidebug-annotation-loop.md,spec/knowledge/_inbox/done/annotator-focus-guard-host-modal-focus-trap.md -->
<!-- disputed: since=2026-12-04 fps=a0563092,c3aedc78 -->

fenix-ui-debug skill 把任意 http(s) URL 的活页面接入 dashboard 批注框架：目标页经 dashboard 内反向代理搬到同源注入批注器，批注复用 prototype_io 落盘回流驱动修订。全部改动落在 dashboard 与 skills 层，不引入新进程、新端口、新依赖。

## 规则

### 接入形态：dashboard 反向代理（唯一通用解）

- 任意 URL 批注必须把目标页搬到 dashboard 同源下（批注器的 CSP/事件注入假设）：iframe 直载受 X-Frame-Options/CSP 限制；一次性抓取 + `<base>` 改写会破坏 SPA 的 `/api/` 相对 fetch（跨源 CORS）；反向代理是唯一通用解，延续 dashboard 单进程承载、一条隧道全覆盖、零生命周期哲学。
- 安全边界：session.json（`<project>/.fenix/ui-debug/<session>/`）只能由本机 skill 脚本写入，HTTP 通道无「注册任意 URL」入口，代理不构成开放代理；scheme 白名单 http/https；target 路径拒绝 `.`/`..` 点段；代理只透传 GET/HEAD（目标页写请求 405 属预期，SKILL.md 已披露）。

### 路由面（core/dashboard/routes/）

- `GET /uidebug/<project>/<session>` = wrapper 页（顶栏 + iframe；无尾斜杠也可，不 301）。
- `GET /uidebug/<project>/<session>/~/<path>` = 反向代理：sub_path 保留原始 percent-encoding（不 unquote/re-quote）；query 经 parse_qsl 语义化往返，对原始 query 形态的断言须用 handler 记录的 self.path。
- `GET /uidebug-assets/annotator.js` = 伺服 `skills/fenix-prototype/assets/annotator.js`（单源复用，不复制）。
- `POST /api/uidebug/<project>/<session>/feedback` = 复用 prototype_io.append_feedback（`/api/` 前缀硬约束不变）。
- 批注管理三通道共用守卫 `_uidebug_feedback_dir`（session 段校验 + 目录圈定项目根内）：GET 列表、POST 带 `{id,text}` 更新 / 无 id 追加（服务端补 id，响应回带）、DELETE `?id=` 删除。

### 同源改写（rebase）

- 三层改写：静态 HTML 属性（src/href/action/poster/srcset/style，仅根相对 `/` 值）+ 运行时补丁脚本（fetch/XHR/EventSource/history/window.open + 元素属性 setter + MutationObserver 兜 innerHTML）+ CSS url()/@import。
- 豁免前缀：代理前缀自身、`/uidebug*`、`/api/uidebug/`——豁免即幂等，重复改写无害。
- `<base>` 标签必须剥除；30x 不在服务端跟随，Location 同源改写后原状态码交浏览器（urlopen 探测自动跟随仍落代理通道）；上游响应头最小化 + 剥 CSP/X-Frame-Options；恒 no-store。
- 批注器 POST 用 `window.__fenixUidDebugNative.fetch`（补丁备份的原生 fetch）兜底，防目标应用再包装 fetch。
- SSE 防钉死三层防护缺一不可：fetch_upstream 按 event-stream 响应头短路返回空体 + 读体分块加 60s 总时限 + 路由层对事件流端点 204 快速失败。目标应用的 SSE（响应头即到、正文永不 EOF、心跳保活令 socket timeout 永不触发）会把代理线程无限钉死——批注 dashboard 自身页面时必触此坑。

### 批注器单文件双模式

- `window.__FENIX_ANNOTATOR_MODE__="uidebug"` 开关 uidebug 形态：端点从 pathname `^/uidebug/([^/]+)/([^/]+)(?:/|$)` 推导；锚=任意元素（CSS selector：唯一 id 截断链，否则 body→element 的 tag:nth-of-type 链）；annotation 增 `page` 字段=代理内 pathname（SPA 页内路由可定位）。原型模式行为零变化（109 项原型回归守卫）。
- 批注面板挂 Shadow DOM（`attachShadow({mode:"open"})`，try/catch 降级光 DOM）：host 元素显式重置可继承属性 `color/font`——宿主深色主题配色穿透 shadow 边界的通道只剩继承；`:host{all:initial}` 兜底；表单元素不继承字体，`.fpa-btn`/`.fpa-input` 补 `font:inherit;color:#333`（深色宿主下按钮文字不可读的根因=继承宿主 color:#fff）。
- 事件从 shadow 冒出后 target 重定向为 host：点选拦截在 preventDefault 前排除 host 元素，resolveAnchor 的 uidebug 分支排除 host 元素。
- 「已提交意见」列表：uidebug 模式以服务器列表为真相源（GET 整表渲染，含编辑/删除按钮；提交/更新/删除成功后整表刷新）；原型模式仍走本会话内存态，批注管理通道不开放。

### 焦点护栏（宿主页弹窗 focus trap 对抗）

- 批注器内置焦点护栏：在 window **捕获阶段**监听 `focusin` / `focusout`，事件 target 在批注面板内（shadow 形态即 `#fpa-root` host 元素；attachShadow 不可用降级光 DOM 时为面板真实节点），或 `focusout` 的 `relatedTarget`（即将获得焦点的元素）在面板内，一律 `stopImmediatePropagation()`。效果：页面侧监听（含弹窗 focus trap）对涉及面板的焦点事件不可见，宿主页 Modal/Drawer 打开期间批注面板照常输入。
- 护栏必须同时截 `focusin` 与 `focusout`（含 relatedTarget 判定）：只截面板自身的 `focusin` 不够——焦点从弹窗元素移入面板时，弹窗自己的 `focusout`（relatedTarget = 面板）若被页面看到，「focusout 后延时复查 activeElement」型 trap（react-focus-lock 形态）仍会在下一拍把焦点夺回。
- 护栏挂在 window 捕获阶段是结构性要求：事件派发顺序为 window 捕获 → document 捕获 → … → target → … → document 冒泡 → window 冒泡，window 捕获先手截断可同时拦住冒泡型 trap（antd 6 的 Modal/Drawer：`@rc-component/dialog` 经 `useLockFocus`/`lockFocus` 在 window 冒泡阶段监听 `focusin`，`document.activeElement` 不在弹窗面板内即聚焦弹窗内首个可聚焦元素）与捕获型 trap（Radix FocusScope：document 捕获阶段）；面板边界上的冒泡拦截拦不住捕获型。
- 护栏只隔离「页面 ↔ 批注面板」的焦点事件：页面自身元素之间的焦点事件不受影响，页面 trap 对面板外的页面元素照常生效。
- 护栏边界两条：window 捕获阶段且**注册早于**批注器的页面监听截不住（同节点同阶段按注册顺序触发；弹窗 trap 都在弹窗打开时才注册，晚于批注器注入，常规形态不受影响）；原生 `<dialog>.showModal()` 使弹窗外元素 inert 属浏览器机制而非事件拦截，不在护栏范围。

### 批注数据管理

- 批注条目带稳定 id（`fb-<ms>-<hex6>`）；更新只改 text + 补 edited 时间戳；删除按 id 移除；全部走锁内读-改-写（先 feedback_file_lock 再 prototype_io 线程锁，形态分派与 append 同口径，mutate 返回 True 才落盘）。
- `load_feedback` 惰性给历史无 id 条目补 id 并落盘；其「missing」返回有文件缺失与无需迁移两义，判空列表须按 target.is_file()。
- DELETE 的 query 是 parse_qs 形态（值为 list），取值须 `(query.get("id") or [""])[0]`——按标量 str 判会恒 400。

### 入口与 session 契约（skill 侧）

- 入口 URL 末段拆分约定：`http://h:3000/app/page2` → target `http://h:3000/app` + entry `page2.html`（session.json 带 entry 字段，wrapper iframe 直开入口）；`http://h:3000/` → 整站；query 不继承。单源 `core/dashboard/uidebug_io.py`（split_target_url / normalize_target 点段拒绝 / normalize_entry / write_session / load_session）。
- `skills/fenix-ui-debug/scripts/uidebug_serve.py` 镜像 proto_serve.py：不自行拉起 dashboard；端口候选链 `--dashboard-port` > `~/.config/fenix-harness/dashboard.yaml` port: > 8787；按 realpath 匹配 /api/projects 注册名；先落盘 session.json 再端到端验证 wrapper+代理入口。
- 退出码：0 ok / 2 输入错 / 3 dashboard 不存活 / 4 项目未注册 / 5 wrapper 验证失败（dashboard 版本过旧）/ 6 target 不可达（502 或上游非 200）/ 1 工具自身异常（stderr ok:false JSON）。

### 代理页内驱动验证纪律

- uidebug 代理页里批注面板默认「批注模式」的遮罩会拦截真实点击：Playwright 驱动页签切换前必须先点「浏览模式」；前端文案随浏览器 locale 变英文，断言按按钮 data-testid 或双语兜底。
- 批注面板 shadow host 是 0×0 空 div：`waitForSelector('#fpa-root')` 默认等 visible 会超时，须 `{ state: 'attached' }`；页面级接受 confirm 后 playwright-cli 的 modal 记账可能残留「already handled」报错，属工具侧口径非产品缺陷。
- 驱动 dashboard 自身深档主题走 localStorage `fenix.theme=dark`（embed=1 时主题走 URL 参数且锁定，代理页未带 embed=1 走 localStorage），断言 computed backgroundColor + 截图目检。
- hash 路由页对同一 URL `page.goto` 是同文档导航，SPA 状态（如已打开的弹窗）会跨脚本残留；取证/驱动前先 `goto('about:blank')` 或 `reload` 重置现场。
- antd v6 已无 `.ant-modal-content`（Modal 语义键改名 `container`），按旧类名落选择器或断言会落空。
- Chromium 中 `element.blur()`（焦点落到 body）不派发 blur / focusout 事件，不能用 blur 验证 focus trap 是否生效；验证焦点迁移要把焦点移到另一个可聚焦元素再断言。

- wrapper 语言（2026-12-16）：wrapper 地址接受 `?lang=en|zh`（缺省 zh），控制顶栏「轮次/重载」文案与 `<html lang>`，并把 `lang` 透传到 iframe src 让代理页内的批注器跟随（`core/dashboard/uidebug_proxy.py` build_wrapper_html 的 lang 参数、`static_routes.py` 解析）。

## 代码锚点

- 路由面与批注三通道：core/dashboard/routes/static_routes.py（wrapper/代理/资产派发、feedback GET/POST/DELETE、守卫 `_uidebug_feedback_dir`）
- 代理改写与上游取数单源：core/dashboard/uidebug_proxy.py（rebase 三层、fetch_upstream、SSE 短路）
- session 与批注数据单源：core/dashboard/uidebug_io.py；落盘复用 core/dashboard/prototype_io.py（公共别名 FEEDBACK_THREAD_LOCK / isolate_corrupt_feedback）
- skill 脚本：skills/fenix-ui-debug/scripts/uidebug_serve.py；批注器单源 skills/fenix-prototype/assets/annotator.js（焦点护栏 = 该文件内 window 捕获阶段 focusin/focusout 监听段）
- 守卫测试：tests/test_dashboard_uidebug_routes.py（含 TestFeedbackManageApi）、tests/test_fenix_prototype.py（原型回归）、tests/test_annotator_focus_guard.py（焦点护栏：bubble/capture/early/delayed 四种 trap 形态 + 光 DOM 降级 + 非面板元素对照，Playwright/Chromium 缺失即 skip）

## 溯源

- 2026-11-28 2026-11-28-uidebug-annotation-loop（spec/knowledge/_inbox/done/2026-11-28-uidebug-annotation-loop.md） — 新建本页：fenix-ui-debug 任意 URL 界面调试批注环（反向代理同源接入与安全边界、路由面全通道 wrapper/反向代理/资产/批注落盘/批注管理、rebase 三层与 SSE 三层防钉死、批注器单文件双模式与 Shadow DOM 隔离、批注管理 API 与数据管理、入口拆分与 uidebug_serve 契约、代理页内驱动验证纪律）
- 2026-12-14 annotator-focus-guard-host-modal-focus-trap（spec/knowledge/_inbox/done/annotator-focus-guard-host-modal-focus-trap.md） — 折叠批注器焦点护栏条款：window 捕获阶段截断 target/relatedTarget 在面板内的 focusin/focusout，宿主页 Modal/Drawer focus trap（antd 6 冒泡型、Radix 捕获型、react-focus-lock 延时复查型）打开期间批注面板照常输入；护栏边界（早注册监听、原生 dialog.showModal inert）与驱动取证纪律（hash 路由同文档导航残留、antd v6 无 .ant-modal-content、Chromium blur 不派发 focusout）同批入库
