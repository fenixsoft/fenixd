# 验证报告：add-update-proxy

> ⚠️ 本报告由框架于 2026-12-21T09:28:48Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-21T09:28:42.529857+00:00+run-result@mtime1797845327242519595

## 结论：✅ 通过（verified）

**状态：verified — 18/18 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 18/18 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 18 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 8.07M |
| 本链增量 Token（输出） | 0.12M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| web-update-proxy-section-elements | 设置页「自动更新」页签代理区元素与交互：更新面板可见，代理标题、说明文案、代理输入框（占位 http://127.0.0.1:7890）与「检查」按钮可见，输入草稿后检查按钮启用且点击不被拦截（出处 core/dashboard/static/src/app.tsx:463 /settings 路由、pages/settings/index.tsx:780 update 页签条件渲染、pages/settings/components/UpdatePanel.tsx:702-741 代理区） | pass | 0/8 | - |
| web-update-proxy-narrow-viewport | 窄屏（<768px）代理区布局：行容器用普通 flex（antd Space 的 item 包裹层会让 Input maxWidth:100% 以内容宽为基准而失效），输入框收缩不越界视口、不溢出，检查按钮可见可点（出处 UpdatePanel.tsx:711-725 flex 行容器注释、tasks 5.4 窄屏两档要求；settings 页签移动端同构渲染） | pass | 0/6 | - |
| api-update-mirror-get-proxy-field | GET /api/update/mirror 读侧扩 proxy 字段：200 + mirror/presets/enabled/proxy 四键结构完整，proxy 为字符串（空串=未配置，归一后返回）（出处 core/dashboard/routes/update_routes.py:145-183、core/dashboard/routes/base.py:882 路由） | pass | 0/2 | - |
| api-update-proxy-post-invalid-rejected | POST /api/update/proxy 非法值拒绝：socks5://、无协议、无端口、非字符串均 400 + invalid-proxy 稳定机器码，不落盘（校验单源 normalize_proxy，dashboard 只落盘不重复校验；出处 update_routes.py:251-292、base.py:984 路由注册、core/self_update.py:729、specs/auto-update/spec.md「代理值格式校验」） | pass | 0/8 | - |
| api-update-proxy-check-unreachable | POST /api/update/proxy-check 探测失败是业务结果而非 HTTP 错误：死端口代理恒 200 + ok:false + error 指明失败主机（连接拒绝即时返回，零外网依赖）；非法格式 400 + invalid-proxy 且不发起探测（不读不写配置；出处 update_routes.py:294-323、core/self_update.py:814 _PROXY_CHECK_URLS 与 817-850 proxy_check、specs/auto-update/spec.md「代理不可达检查失败不保存」「检查接口对非法格式不探测」；死端口用 127.0.0.1:13——normalize_proxy 端口须 ≥2 位数字，个位数端口会被格式门先拦） | pass | 0/5 | - |
| cli-proxy-normalize-validation | normalize_proxy 校验单源全矩阵：合法 http(s)://[user:pass@]host:port 与尾斜杠归一剥除；socks5/socks5h、无协议、无端口、路径尾巴、查询、片段判 None；非字符串/空串/空白按未配置回空串（出处 core/self_update.py:724-743 _PROXY_VALUE_RE 与 normalize_proxy、tasks 1.1） | pass | 0/4 | - |
| cli-proxy-config-load-mirror-default | load_update_config 读 proxy 与代理态 mirror 缺省（design D3）：proxy 缺失/空串/非字符串回空串、字符串 strip 采纳；mirror 键缺失/显式 null/非字符串垃圾=「未表达」随代理态切缺省（proxy 非空→官方直连空串，否则缺省镜像），显式字符串键（含显式空串=官方）原样不被代理改写（出处 core/self_update.py:185-224、specs/auto-update/spec.md「代理态下未表达选择的缺省源为官方」「代理不改写用户显式选择」） | pass | 0/12 | - |
| cli-proxy-build-opener-single-source | _build_opener opener 构造单源（design D1）：空 proxy → 默认 opener，其 ProxyHandler 代理取自进程环境变量（https_proxy 语义与现状逐字相同）；非空 → 专用 ProxyHandler 的 http/https 同值（四出口统一经它取 opener，禁止各自拼接；出处 core/self_update.py:476-490） | pass | 0/6 | - |
| cli-proxy-check-side-fake-proxy | 检查侧网络出口经代理（本地假代理实证，design D8）：_http_get/_probe_http_get 对假代理发 CONNECT api.github.com:443 / CONNECT github.com:443（假代理记录请求行即断连，TLS 握手失败属预期），fetch_latest_release 配 proxy 归因 QueryError；http_get 注入缝优先时假代理零记录、proxy 不参与（测试零触网；出处 core/self_update.py:507、766、564-569、design D2） | pass | 0/6 | - |
| cli-proxy-check-probe-entry | proxy_check 探测入口判定矩阵（design D4/D5）：注入缝两主机任一状态码 → ok:true + latency_ms；api.github.com 单主机失败 → ok:false 且 error 含主机名（两者都通才判成功）；非法格式 → ok:false + invalid:true 不探测；真实死端口（127.0.0.1:13 连接拒绝即时返回）→ ok:false + error 含 github.com，全链无外网依赖、不读不写配置（出处 core/self_update.py:814 _PROXY_CHECK_URLS、817-850 proxy_check） | pass | 0/7 | - |
| cli-update-proxy-docs-deliverables | 文档交付物在位（tasks 7.1 中英同批）：09-config 中英 update 表 update.proxy 行、18-api-reference 中英两 POST 端点行与 mirror 行补「含 proxy」、13-self-update runbook 中英「配置 update.proxy 走本地代理」节（出处 docs/help/reference/09-config.md:567、docs/help/reference/18-api-reference.md:165-167、docs/help/runbooks/13-self-update.md:167、docs/help/en/reference/09-config.md:559、docs/help/en/reference/18-api-reference.md:166-167、docs/help/en/runbooks/13-self-update.md:120） | pass | 0/8 | - |
| api-update-proxy-reset-unsaved | 前置夹具（自建「代理未保存态」）：POST /api/update/proxy 写空串清除已保存代理，读侧确认 proxy 已回空串——web-update-proxy-check-fail-no-save 的「清除按钮未出现」断言以未保存态为前提，上轮 save-roundtrip 落盘值（/root/.fenix/config.yaml update.proxy=http://127.0.0.1:7890）跨轮残留会使其误判失败；空串经 normalize_proxy 按未配置归一回空串、write_update_proxy 落显式空键=清除语义、mirror 键零触碰（出处 update_routes.py:251-292、config_admin.py:3651、specs/auto-update/spec.md 清除语义） | pass | 0/5 | - |
| web-update-proxy-check-fail-no-save | 代理检查失败路径（真实后端探测死端口）：点击「检查」触发 POST /api/update/proxy-check，探测失败回显可读原因（代理检查失败：…）且不落盘——「清除」按钮不出现即未保存（出处 UpdatePanel.tsx:252-281 检查流程与 742 清除按钮条件渲染、core/dashboard/routes/update_routes.py:294-323 proxy-check 端点、locales/zh-CN.ts:2053 failed 文案；场景链前置：须在代理未保存态执行（由前置夹具场景 api-update-proxy-reset-unsaved 自建，见 depends_on）） | pass | 0/4 | - |
| cli-proxy-apply-side-fake-proxy | 应用侧网络出口经代理（本地假代理实证）：download_and_verify（未注入 download_impl/http_get）配 proxy 时假代理收到对制品主机 CONNECT github.com:443，通道穷尽收口 ApplyError("download") 且文案含「update.proxy」提示；_fetch_expected_sha256 配 proxy 同经假代理（收口 ApplyError("verify")）；注入缝控制组（download_impl+http_get 注入）假代理零记录（出处 core/self_update_apply.py:542 opener 单源、613/759 失败文案、642-656 _fetch_expected_sha256、717-760 download_and_verify） | pass | 0/8 | - |
| api-update-proxy-post-save-roundtrip | POST /api/update/proxy 合法值落盘与归一：尾斜杠值落盘归一剥除（200 + ok + 归一 proxy），GET 读侧往返一致（同锁 _CONFIG_WRITE_LOCK 原子写；出处 update_routes.py:251-292、config_admin.py:3651 write_update_proxy、specs/auto-update/spec.md「保存接口非法值拒绝与合法值往返」；场景链前置：失败路径 web 场景须在未保存态先跑，本场景保存后由清除闭环场景收尾） | pass | 0/5 | - |
| cli-proxy-config-write-face | write_update_proxy 用户级配置写面（FENIX_HOME 沙箱隔离，不触真实 ~/.fenix/config.yaml）：非空值落盘、空串持久化为显式键（≠删键，清除语义）、mirror 键零触碰（design D3 写侧不翻转，防覆写用户显式选择）、返回 {ok, proxy, path}（出处 core/dashboard/data/config_admin.py:3651-3697、_atomic_write_yaml:445 同锁同原子写惯例） | pass | 0/9 | - |
| web-update-proxy-clear-flow | 已保存代理的清除闭环：代理区旁出「清除」链接按钮（mirrorData.proxy 非空才渲染，其出现即证明保存态已拉到前端），点击弹确认 modal、确认后 POST /api/update/proxy 写空串并重拉读侧，「清除」按钮从 DOM 消失（出处 UpdatePanel.tsx:742-751 清除按钮、284-312 清除流程与 modal.confirm、core/dashboard/data/config_admin.py:3651 write_update_proxy 空串=清除；「清除」按钮为交互后移除元素，no_click_interception 无法在断言期对已移除元素断言，以点击+可观察结果覆盖交互） | pass | 0/4 | - |
| cli-proxy-cli-inheritance-fake-proxy | CLI 自动继承配置代理（bin/fenix_update.py 与 dashboard 共用引擎，零独立配置面）：沙箱伪造 dsh profile + config.yaml update.proxy=本地假代理，子进程 check 经假代理收到 CONNECT api.github.com:443（而非直连——引擎 run_check 缺省取 cfg.proxy）、双腿失败退出码 2、last_error 静默落盘（出处 bin/fenix_update.py、core/self_update.py:1256-1270 run_check proxy 缺省来源、core/config.py:40 FENIX_HOME 覆盖） | pass | 0/4 | - |

## 本轮场景集变更

当前稳定场景集共 18 个（第 1 轮）。

- 新增场景 api-update-proxy-reset-unsaved（重新规划，第 1 轮）

