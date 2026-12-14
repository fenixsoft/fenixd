# 验证报告：add-iv-workstation-flavors

> ⚠️ 本报告由框架于 2026-12-14T10:23:14Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-14T10:23:08.605936+00:00+run-result@mtime1797243793254179018

## 结论：✅ 通过（verified）

**状态：verified — 21/21 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 21/21 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 21 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 28.97M |
| 本链增量 Token（输出） | 0.15M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| iv-probe-workstation-capabilities | 探测面承接新能力键：probe_workstation 在 describe 上报 capabilities 时原样返回（含 windows_ssh/linux_ssh/android/terminal，值为 false 也保留），旧版 playgroup（无 capabilities 键）返回 None，registry 缺失仍为未安装语义（tasks 1.1 / design D1-D2）。 | pass | 0/8 | - |
| iv-create-args-by-flavor | 按形态建轮的 create 调用序列：旧版 playgroup + 缺省形态三端口且无 --flavor（逐字节兼容）；新版 windows 三端口 + --flavor windows；linux-ssh / windows-ssh 仅 --ssh-port；android 为 --adb-port + --viewer-port；台账记录本轮 flavor（tasks 1.1 / design D3）。 | pass | 0/23 | - |
| iv-flavor-gating-infra-fail | 能力门控：配置形态未就绪（能力键为 false 或旧版 playgroup 无该键）时自动轮 infra 失败落账（原因含「形态未就绪」、不建容器）；旧版 playgroup 缺省形态照常建轮；配置非法形态名回退 windows 且不落 infra 失败（tasks 1.1 / spec「形态未就绪的自动轮」「非法配置回退」）。 | pass | 0/13 | - |
| iv-signal-flavor-precedence | 形态来源优先级：触发信号显式 flavor 覆盖配置 iv.flavor；自动追加轮（立项声明 divert）只取配置；信号携带非法形态名回退 windows 并留痕而非 infra 失败（tasks 1.1 / design D1）。 | pass | 0/7 | - |
| iv-agent-guidance-by-flavor | 工位指引按轮次形态分支：windows 保留桌面命令面（drive / run-visible）；windows-ssh 给 PowerShell / push；linux-ssh 给 bash 与 /workspace；android 给 playgroup adb 与 exec；四形态指引文本互不相同（tasks 1.1 / spec「agent 车道场景执行与留痕」）。 | pass | 0/12 | - |
| iv-playgroup-summary-viewer-kind | 数据面白名单：flavor 缺字段默认 windows；viewer_kind 推导（windows/android 有 viewer→vnc，SSH 形态有 viewer→terminal，无 viewer→null）；terminal_available 独立表示 terminal 字段；capabilities 原样透出、缺失不补造；ssh/adb/creds_file/creds_key 与 terminal URL 不透出（tasks 1.2 / spec「端点形态字段透出」）。 | pass | 0/13 | - |
| iv-trigger-route-flavor-gating | trigger 路由形态受理：非法形态 400 且不写信号；形态未就绪 200 + flavor_unavailable 且不写信号；就绪形态通过形态门后受 daemon 托管守卫约束（未托管 409）；受理成功信号文件携带显式/配置/缺省形态（缺省 windows），不带 flavor 的响应体与既有键一致（tasks 1.3 / design D4）。 | pass | 0/15 | - |
| iv-config-iv-flavor-echo | 有效配置视图回显 iv.flavor：缺失/非法归一为 windows，合法配置原值回显，供详情页确认层取缺省（tasks 1.4 / design D7）。 | pass | 0/4 | - |
| iv-timeline-node-flavor-data | 时间轴 integration-verify 节点输出 flavor：显式台账值透出，旧台账缺字段按 windows 读取（tasks 1.3 / design D8）。 | pass | 0/4 | - |
| iv-frontend-unit-tests | 前端形态/实况文案纯函数与新页签逻辑测试：node --test 运行全部 iv*.test.mjs（含新增 ivFlavorSelector / ivViewerKind 与既有 IV 测试），并跑 i18n 键登记守卫（intlIdsRegistered 要求新增键在 zh 目录登记）与 en 覆盖子集守卫（localePreference），全部通过（tasks 2.2/2.3/2.4）。命令出处：core/dashboard/static/package.json scripts.test。 | pass | 0/3 | - |
| iv-skill-docs-flavor-coverage | 技能面与帮助文档按形态覆盖：SKILL.md 给出四形态命令面与 playgroup adb、/workspace 边界；Dashboard 手册含「工位形态」与「终端实况」；工位指南含 iv.flavor；API 参考含 flavor_unavailable（tasks 3.1/3.2）。 | pass | 0/10 | - |
| iv-knowledge-pages-flavor | workstation-integration 域四篇知识页同步：integration-verify 含 flavor/capabilities，timeline 页含 viewer_kind/terminal，panel 页含 viewer_kind，skill 页含 windows-ssh 与 adb（tasks 3.3）。 | pass | 0/8 | - |
| seed-fixture-iv-flavor-rounds | 为 dashboard 观察面场景写入夹具：在 scheduling-showcase 夹具补两条 done SPEC 的 STATE 条目与轮次台账——c-iv-flavor-term（flavor=linux-ssh，失败于场景 2）、c-iv-flavor-win（旧台账无 flavor 字段，用于默认 windows 回归）。数据源与 fixtures 供给同路径（/root/scheduling-showcase，见 bin/fixture_scheduling_showcase.py:64）。 | pass | 0/5 | - |
| api-summary-endpoint-flavor-fields | GET /api/playgroup/summary 白名单端点字段：每个端点必须含 flavor / viewer_kind / terminal_available，且不得出现 ssh/adb/creds_file/creds_key（additionalProperties=false），capabilities 原样透出（tasks 1.2 / spec「端点形态字段透出」）。环境依赖：被测机 playgroup describe 可用（/root/fenixd-playgroup）。有 fallback: 三类 viewer_kind 推导由 cli 场景 iv-playgroup-summary-viewer-kind 注入式覆盖。 | pass | 0/5 | - |
| api-trigger-invalid-flavor-400 | POST trigger 携带非法形态 flavor=macos 返回 400 且不写信号（tasks 1.3 / spec「非法形态」；spec 名/项目/状态门均满足的 c-sched-done 夹具）。 | pass | 0/2 | - |
| api-trigger-ready-flavor-daemon-gate | POST trigger 携带恒可用形态 flavor=windows：通过形态合法性/就绪门后落到 daemon 托管守卫（夹具项目未托管 → 409），证明未带形态的既有语义未被形态门破坏（tasks 1.3 / design D4）。环境依赖：夹具项目 daemon 未托管（hosting=stopped）。有 fallback: 形态门控分支由 cli 场景 iv-trigger-route-flavor-gating 注入式覆盖。 | pass | 0/2 | - |
| api-config-iv-flavor-echo | GET /api/config?project=<fixture> 生效视图回显 iv.flavor：未配置时为 windows（tasks 1.4 / design D7；配置来源 core/dashboard/data/config_admin.py read_effective_config）。 | pass | 0/3 | - |
| web-trigger-single-flavor-entry | playgroup 仅 windows 可用时（summary 经 mock 固定 capabilities=null 自建单形态前提），done SPEC 详情页触发入口保持既有形态（无形态选择器）：按钮可见可点，确认层说明追加轮语义且不含「工位形态」（tasks 2.2 / spec「单形态零视觉变化」）。导航出处：core/dashboard/static/config/routes.ts:47-48，hash 路由 core/dashboard/static/config/config.ts:114。 | pass | 0/5 | - |
| api-timeline-node-flavor | GET /api/specs/<spec> 时间轴节点 flavor 字段：linux-ssh 台账节点输出 flavor=linux-ssh，旧台账缺字段输出 windows（tasks 1.3 / design D8；夹具由 seed-fixture-iv-flavor-rounds 写入）。 | pass | 0/6 | - |
| web-timeline-terminal-flavor-node | SPEC 详情时间轴渲染 linux-ssh 轮次节点：节点 meta 显示「Linux SSH」、失败注记「失败于场景 2」（tasks 2.3 / spec「Linux 轮节点」）。夹具由 seed-fixture-iv-flavor-rounds 写入。导航出处：core/dashboard/static/config/routes.ts:47-48（/projects/:name/:spec → ./projects/detail），hash 路由 core/dashboard/static/config/config.ts:114。 | pass | 0/3 | - |
| web-timeline-default-windows-flavor-node | 旧台账无 flavor 字段时节点 meta 按 windows 渲染为「Windows 桌面」（tasks 2.3 / spec「时间轴集成验证节点」旧台账缺字段按 windows）。夹具由 seed-fixture-iv-flavor-rounds 写入。导航出处：core/dashboard/static/config/routes.ts:47-48，hash 路由 core/dashboard/static/config/config.ts:114。 | pass | 0/2 | - |

## 本轮场景集变更

当前稳定场景集共 21 个（第 1 轮）。

- 移除场景 api-trigger-flavor-unavailable（理由：本机 playgroup 已随本轮实现上报 capabilities.android=true（describe 实测），四形态全部可用，真实 API 的 200+flavor_unavailable 分支在验证环境不可达（409 是 daemon 托管守卫的正确行为）；该分支已由 cli 场景 iv-trigger-route-flavor-gating 注入式 capabilities 覆盖五项未就绪断言。）

