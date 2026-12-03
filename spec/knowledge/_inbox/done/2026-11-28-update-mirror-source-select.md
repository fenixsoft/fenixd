# dashboard 配置写面与受控 Radio 的两条工程结论（下载源自选实现，2026-11-28）

## 1. 用户级 config.yaml 写面：未管段也要走 _CONFIG_WRITE_LOCK

- 设置页既有配置写单源：`core/dashboard/data/config_admin.py` `write_config`（公开函数持 `_CONFIG_WRITE_LOCK` 委派 `_*_locked`）——**整文件读-改-写**（mkstemp + `_CONFIG_HEADER_COMMENT` 回写 + fsync + os.replace），只合并受管键白名单，未管段原样保留。
- 新增非受管段写入（本例 `update.mirror`，引擎语义不进设置页受管键体系）时**不得自起 yaml 写面**：必须同锁，否则与设置页保存并发时两个整文件重写互覆盖（读-改-写竞态丢段）。落地形态：`config_admin.write_update_mirror`（公开持锁 → `_write_update_mirror_locked`），守卫与原子写惯例照抄 write_config；校验语义单源留在引擎（`core/self_update.py normalize_mirror`），dashboard 只落盘不重复校验。
- 测试缝：写端 patch `core.dashboard.data.USER_CONFIG_PATH`（门面属性），读端 patch `core.self_update.USER_CONFIG_DIR`——两端指同一 tmp 文件即可做 round-trip。

## 2. 受控 Radio.Group 的「纯 UI 选择态」必须独立 state

- antd Radio.Group 受控 value 从数据推导（本例：命中预设 id→预设 / 非空未命中→custom / 空→official）时，「选自定义但不落盘」的中间态**不能只靠 onChange 设草稿**——value 仍被推导值顶回，Radio 视觉不选中、条件渲染的输入框永远不出现。
- 解法：独立 `customActive` state 并入推导链首位（`customActive ? 'custom' : derived`）；预设点选时 `setCustomActive(false)`。真机 playwright 点选即暴露（snapshot 显示 `[active]` 而非 `[checked]`），纯代码审查难发现。

## 附：本功能的生效链与实测口径

- 生效链：保存 → `~/.fenix/config.yaml update.mirror` → 下一次「一键更新」编排受理时读配置（`self_update_apply` ctx.config.mirror）→ 制品/sha256 下载 URL 前缀替换（API 检查永不走镜像）。无需重启。
- 镜像实测与边界（ghfast.top 推荐/社区镜像易死/无防篡改）见 `docs/help/runbooks/13-self-update.md`「配置 update.mirror 走大陆镜像」节，不在此重复。

# 缺省镜像通道与下载加固（v0.2.2 通道面，2026-11-28 追加）

## 3. 配置键「缺失」与「显式空串」是两个语义，数据类缺省值不能承载业务缺省

- 用户实证直连 GitHub 制品链路不稳定（Connection reset / 慢速滴流）后，产品决策变为「镜像=缺省通道」。此时 `UpdateConfig.mirror: str = ""` 的数据类缺省（表「未配置」）与 `load_update_config` 读出的 ""（曾表官方直连）撞车——三态只能靠**键存在性**区分：键缺失/非 str → `UPDATE_MIRROR_DEFAULT`；显式 `""` → 官方直连；字符串 → 原样（normalize 校验在写入口，读侧不拒垃圾值以免检查面瘫痪）。
- 落盘面必须配合：`write_update_mirror("")` 从「删键」改「持久化空串键」，否则 UI 选官方后重启又滑回默认镜像。教训：**「未表达选择」与「表达了反选」需要不同的持久化形态**；测试用例名直接写语义（test_explicit_empty_mirror_is_official / test_get_defaults_mirror）。
- 分离进程接线坑：apply 编排进程由 CLI 装配 context（`build_context_from_args` 不注入 config），旧的 `ctx.config.mirror if ctx.config else ""` 会让真实 apply 永远直连——默认通道语义必须 `run_apply_orchestration` 开头 `if ctx.config is None: ctx.config = load_update_config()` 补解析。注入缝里手工构造 ctx 的测试不受影响（config 非 None 不重解析）。

## 4. 下载加固的三个防线与测试注入缝

- 双通道候选单源：`core/self_update.py download_channel_urls(url, mirror)`（镜像在前直连兜底、去重保序、显式官方仅直连不绕道）；`download_and_verify` 与 `_fetch_expected_sha256` 都走它，逐通道 try/except 清半截产物，穷尽才收口 `ApplyError("download")`（文案含 "update.mirror" 保既有断言）。
- 慢速滴流：urlopen timeout 是 socket 空闲超时，滴流永不触发——每 attempt 起 `time.monotonic() + DOWNLOAD_WALL_DEADLINE_S(600s)` 墙钟，read 循环内超限 raise socket.timeout 进既有重试链。
- 干净截断：Content-Length 已知时 EOF 后 `done != total` 直接 `http.client.IncompleteRead` 进重试（不等 sha256 拦——早失败、重试快）；headers 读取用 `getattr(resp, "headers", None)` 防御测试假响应。
- 测试缝：通道回退用 `download_impl` 记 URL 序列（impl 面不套 _download_file 重试，恰一次断言）；墙钟 monkeypatch `time.monotonic` 迭代器 `[0.0, 1e9]` 后续 repeat(0.0)；sha 通道回退传显式 `http_get`（默认 getter 走 `_http_get_bytes`，假响应缺 status 属性会判非 200）；**sha256 硬门是真的——夹具期望值必须 hashlib 出真实载荷哈希**。

## 5. Windows NSSM/sc dashboard 承载兜底

- `collect_hosted_targets` 原 docstring「dashboard unit 为 systemd 专属承载」在 Windows 客户端是换装杀手：用户手工 NSSM 服务（工作目录=旧框架根）不停，rename 句柄锁必败。修复：systemd 未命中 → `windows_service_installed() + windows_service_active()`（`core/systemd_hosting.py`，`sc query` rc==0 + 输出含 RUNNING；STOP_PENDING 不含 RUNNING 子串无歧义）兜底纳管；`_default_stop_units/_default_start_units` 按 `pal.IS_WINDOWS` 分派 sc/systemd（pal.IS_WINDOWS 是平台分支唯一合法替身，proc_utils 先例）。
- 测试：monkeypatch `pal.IS_WINDOWS` 断言 ops 序列；非 Windows 门短路不触 `sc`（`_run_sc` 打桩 boom 断言零调用）。

## 6. v0.2.3 追加：Job 句柄移交（瞬时触发方守护语义误伤）与 check 阶段镜像探测

- **KILL_ON_JOB_CLOSE 守护语义误伤一次性触发方**（客户端分析报告根因三，阻断级）：`_attach_job` 的 daemon 死亡联动子树自杀语义，对「受理即退」的 CLI 触发方反向成立——触发方退出=句柄表销毁=Job 关=编排进程被秒杀（零日志、status 卡 running）。修法＝`_attach_job(popen, keep_job_after_parent=False)`：assign 后 `DuplicateHandle` 把 job 句柄移交子进程自持（父→子移交，镜像先例是 bind_to_parent 的子→父）；子进程无需感知句柄，自然退出时句柄关 Job 关、KILL 落已亡进程=空操作。两后端同构签名（linux 形参对齐接收并忽略），调用方免平台分支；**瞬时触发方位点（spawn_apply）=True，常驻服务方位点不传**。教训：Windows Job 守护语义的正确形态取决于「父进程生命周期形态」，不是普适默认。
- **check 阶段镜像健康探测**：镜像通道健康在 apply 失败前不可见（报告建议 3）。`_probe_mirror_url`（Range GET 1 字节、10s 超时、2xx/3xx=可用不跟随 302、异常/4xx/5xx=原因串）+ run_check 写 `status.mirror_warning`（恒写键，mirror 空或探测通过写 None 清旧告警）。关键边界：探测失败**不改变** update_available、不计 failure_count——它是「告警」不是「检查失败」，镜像失败后 apply 双通道仍会回退直连。测试缝沿用 `_fake_http.calls`（记 url+headers dict）；探针 URL 形态=mirror 值+原路径（mirror 无 /https://github.com 尾巴时产物不含 github.com 段——别在测试里想当然写双段形态）。
- 文档：docs/help/runbooks/13-self-update.md 增「CLI 触发编排秒退（≤v0.2.2 已治本）」节+三行排障表+「镜像健康探测」节；skill 不出现=重跑安装器（幂等）句入排障表。
- 范围外：BOM 防御（readProfileManifest）在 dsh-app-boot 侧（dsh 仓），非 fenixd。

## 7. v0.2.4 追加：running 孤儿豁免——「在飞拒绝」守卫必须与进程死亡面成对设计

- 客户端实证（v0.2.2→v0.2.3 那次更新）：编排由 v0.2.2 代码发起（Job 随 dashboard 句柄表），停服→异步换装的窗口里 dashboard 进程退出联动 KILL_ON_JOB_CLOSE 秒杀编排——swap 已完成（新版落盘）而收尾 mark 未跑，status 永久停留 running；`spawn_apply` 只对 queued 有孤儿豁免（`_queued_orphaned`），running 无豁免 → 永久 409「更新编排已在进行中」，更新通道楔死且 UI 无提示。
- 修复形态：`apply_running_orphaned(apply_seg)`＝`started_at` 与 `stages[-1].ts` 较新者超 `APPLY_LOCK_STALE_S`（2h，与锁陈旧宽限同源同窗）判孤儿；spawn 双形态豁免（queued/running），缺失/不可解析时间戳维持「不孤儿」（宁拒不误清——与 queued 口径一致）。状态 API 透 `apply_stale` 布尔，UI running 卡上提示可重触发。
- 设计结论：**「在飞 run 拒绝」类守卫的拒绝依据若只有状态文件（无进程活性探针），必须配对设计「状态孤儿」的判定与豁免路径**，否则任何进程硬杀面（秒杀/断电/kill -9）都把守卫变成永久死锁。宽限窗取锁陈旧同源值——锁面与状态面同一时刻窗一起解楔，两个面不会互相矛盾。
- 测试缝： stale 时间戳用 `to_storage(now_utc() - timedelta(seconds=APPLY_LOCK_STALE_S+60))` 直接写 status.json；route 断言 `apply_stale` 布尔（fresh/missing/终态均 False）。

## 6. 分块请求体与中间代理改写（2026-11-28 客户端 411 修复）

**现象**：客户端（v0.2.3）设置页保存下载源恒「保存失败：Length Required」，本机不可复现（带 Content-Length 的 POST 全链路 200）。

**根因**：dashboard `_handle` 对任何带 `Transfer-Encoding` 头的请求一刀切 411（当年为 keep-alive 失步安全：分块体不会被读体/排空逻辑消费）。客户端浏览器到 dashboard 之间某个中间环节（疑系统代理/TUN 中间盒）把带体 POST 改写成 chunked 分帧 → 被服务端拒。浏览器 fetch 对字符串 body 恒设 Content-Length，直连永远无法复现——**凡「远端用户报错本机不可复现」的 API 层问题，先查服务端对非常规报文形态（无 CL/chunked/TE 值变体）的处置分支**。

**修复**：`_read_chunked_request_body()` 解码分块体（hex 块大小→数据→CRLF→0 块→trailers；上限同 MAX_POST_BODY=256KB→413、坏帧 400、断流 408），`_handle` 对 POST+chunked 解码后照常派发，其余维持 411；`_read_json_body` 顶部优先消费 `_chunked_body`（同一套 JSON/lone surrogate/RecursionError 校验口径）。分块请求恒 close_connection=True（不复用连接，残留随关闭作废——这是比排空更简单的失步免疫）。

**测试注入缝**：http.client 不便手工造 chunked 帧——用原始 socket 发自制分帧报文（`socket.create_connection` + `shutdown(SHUT_WR)` + recv 循环），status 从状态行解析。用例在 tests/test_dashboard_update_api.py `TestChunkedRequestBody`（成功落盘/空体/坏 JSON/坏帧/超限/非 chunked TE 411 保持/GET+TE 411 保持）。

## §8 Windows 编排 cwd 双 bug 的成对教训（2026-11-28 容器实证）

同一行代码的两个半边 bug，分开两天各咬一口：
1. `spawn_apply` 的 `cwd=str(root)`——编排进程 CWD 占坑旧框架根，Windows 禁止
   rename 存活进程 CWD 所在目录 → swap 150ms 内必败（v0.2.6 及之前）。
2. 修复成 `cwd=root.parent` 后漏了 import 面：`-m core.self_update_apply` 靠
   CWD 找 `core` 包 → 编排进程启动即 ImportError、pid 秒死、phase 恒 queued
   （v0.2.7）。PYTHONPATH 注入框架根才完整（v0.2.9）。

方法论：跨平台语义差异（Windows CWD rename 纪律 / POSIX 无此限制）+ 隐式
依赖（`-m` 的包解析面）叠加时，单测 mock spawn 抓不住第二半——只有真机端到端
能暴露。修「进程从哪里跑」必须同时回答「进程从哪里 import」。

### §8.1 swap 竞态第三层：sc stop 异步窗口（v0.2.11）

cwd/PYTHONPATH 都修对后仍 WinError 32：`sc stop` 异步返回，STOP_PENDING 期
间 dashboard python 进程仍在退出中，编排 stop ok 后 170ms 即 rename 旧根。
三件套修复（v0.2.11）：`windows_service_wait_stopped`（sc query 轮询至
STATE=STOPPED，进程真退）+ swap 旧根 rename 0s/2s/4s 三次重试。定位方法=
「基线 rename 四连实验」（编排死/服务停全部成功）把占坑者圈定到编排存活
窗口内，再从 stop→swap 时间差（170ms）推断出异步停机未排空。

### §9 编排进程的死亡通道矩阵：NSSM 树杀 × job close（v0.2.13/v0.2.15）

dashboard（NSSM 服务）触发的更新编排，Windows 上有三重死亡通道，逐一实证于
dockur/windows 容器（v0.2.11→v0.2.15 五轮端到端）：

1. **NSSM 树杀**（AppKillProcessTree）：编排是 dashboard 子进程，编排跑完
   stop 段要停 dashboard 自身时被连带杀。`spawn_apply` Windows 分支加**断树
   中间层**（v0.2.13）：先 spawn 即退中间 python，由它直起编排——编排 PPID
   指向死 PID，NSSM 的 toolhelp PPID 遍历断链（Application 日志 nssm 事件
   1027「Killing PID X in process tree of X」只命中主进程自身=断树生效铁证）。
2. **spawn job 的 KILL_ON_JOB_CLOSE**：断树层的编排经 Popen 直起，**子进程
   默认继承父 job**；中间进程毫秒级退出关闭最后一个 job 句柄时编排被
   KILL_ON_JOB_CLOSE 终止——症状极隐蔽：无 traceback、无 WER、NSSM 事件
   干净（只杀主进程）、status 永久 running。修复（v0.2.15）：job limit flags
   加 `JOB_OBJECT_LIMIT_BREAKAWAY_OK` + launcher creationflags 加
   `CREATE_BREAKAWAY_FROM_JOB`——编排脱离一切 job，三通道全隔离。
3. **AppKillProcessTree=0 不可依赖**：REG_DWORD 正确设置+服务重启后 NSSM
   2.24 仍走树杀路径——进程模型上脱离（断树+breakaway）才是唯一可靠防线，
   服务管理器配置只是纵深。

诊断方法论：编排「无声消失」优先查 **Application 日志 nssm 事件**（不在
System）；死亡时刻与服务 stop 重合 ≠ NSSM 所杀——job close 联动同一时刻发
生且不留事件。CLI（schtasks）触发路径无 NSSM 卷入，是干净的对照实验面；
制品形态 swap 保目录名稳定（fenixd-v0.2.5 目录内容换血），NSSM 指向与
dsh-bundle link 均不断。

## §10 desktop profile 挂接一键化与旧根保留判定（v0.2.20）

- **「不改写」≠「可删其引用目标」**：design D6（编排不自动改写 desktop
  profile）的实现在清理循环漏了守卫——desktop-only 客户端旧版本根
  `dsh-plugins-v0.1.5` 被删，desktop link 全部悬空（用户实测 2026-11-29）。
  修复=清理保留判定：仅当引用旧根的**全部 profile 均已重注册成功**才
  rmtree；desktop 等未重注册 profile 的引用根一律保留并留痕。
- **挂接引擎单源** `core/self_update_apply.rebind_desktop_profile`：
  desktop package.json 中指向 `dsh-plugins-<tag>` 版本根的 link 重写到
  同级最高版本根（目录名形态匹配，悬空旧根可重写）→ `pnpm install`
  （Windows .cmd 经 `cmd /c`，`shutil.which` 解析）→ `verify_plugin_exports`。
  非 fenix link 零触碰；无更新根/exports 缺失 → failed 带可读 detail；
  已全指向最高根 → noop。pnpm_runner/cwd 全注入可测。
- **路由** POST /api/update/desktop-rebind（H18）：在飞编排 409
  update-locked（复用 read_status apply.phase）；absent 404；failed 200+
  ok:false+error（业务结果非异常）。前端 desktopPending Alert 内按钮
  （loading 态+noop/success/fail 三分支 message）。
- **教训**：设计约束「编排不触碰 X」的下游清理逻辑必须按「X 仍引用的
  资源」反向守卫，否则边界名存实亡；文档指引（CLI 手工装配）不能替代
  产品闭环——用户实测三次追着同一缺口，指引写得再细也无人照做。

## §11 救援 agent 兜底：机械更新的失败面要配「体系外」收口通道（v0.2.22）

客户端 v0.2.3→v0.2.21 更新再次卡死（fenixd-update-stall-repair-20261130.md），
暴露的结构性问题：**机械编排的死亡面无法被它自己收口**——swap 败时 dashboard
已停（无人重试）、编排被树杀（无人收尾）、status 卡 running（通道楔死）。
任何「编排内部更努力」都无法覆盖这三态。解法=救援 agent（core/self_update_rescue.py）：

- **触发面成对**：编排 failed 收口点（进程还活着）+ dashboard 常驻扫描线程
  （编排被杀/卡死/NSSM 重启后补扫，15min 周期）。触发条件=failed 且版本差，
  或 running 停滞 >1h（_latest_activity_ts=started_at 与 stages[-1].ts 较新者，
  apply_running_orphaned 同口径）；本地==远端（用户手工解过）不触发。
- **派生形态**：任务书写文件（rescue-task-<ts>.md）→ dsh headless
  danger-full-access，stdin=任务书文件、stdout=log——与 spawn_apply 同源
  断树 launcher（DETACHED|NEW_GROUP|NO_WINDOW|BREAKAWAY，close_fds=False
  因要传句柄）。**必须熬过触发方退出**：编排收口点派生时编排自己马上退，
  dashboard 触发时 NSSM 树杀随时可能来。
- **防风暴三闸**：6h 同窗不重复 / 24h 最多 3 次 / apply 成功清零计数
  （rescue-state.json）。总开关 FENIX_RESCUE_DISABLE（conftest autouse
  注入——否则测试触达失败面会真派生 dsh 进程）+ update.enabled=false 一并停。
- **任务书=实测修复手册的固化**（2026-11-30 报告）：.fenix/stop 旗标停游离树
  （无提权，registry 盲区项目的唯一停机通道）→ VERSION 判断是否已换装 →
  父目录 cwd 直调 core.self_update_apply.main（绕 cwd 自锁）→ 删旗标自动
  拉起 → nssm start（唯一要人：UAC）→ desktop-rebind（500 假败复测）→
  清理 → 终验。
- **治本半边同轮落盘**：停/起面枚举 NSSM fenixd-* 服务（windows_list_services，
  sc query state= all 解析 SERVICE_NAME/STATE）——registry 盲区项目的僵尸
  服务树锁旧根是本次卡死主因，编排自身收编后多数场景不再需要救援。
- **教训**：给「体系外收口通道」设计守卫时，频控状态与业务状态分文件
  （rescue-state.json ≠ status.json，互不污染回滚面）；派生面所有异常
  吞掉只留日志——兜底通道自身的崩溃绝不能变成新的故障面。

## §12 desktop 插件悬空事故（2026-11-30）：清单/实物脱节的清理盲区

- 事故：客户端 08:31 apply 清理 dsh-plugins-v0.1.5 时，desktop profile 的 12 条 node_modules 符号链接仍指向该根（多轮 pnpm 缺席，第二步从未跑成）→ 全部悬空；桌面版重启走磁盘解析才穿帮（重启前靠内存"装活"）。定性：清理判定只读 package.json（清单）不看 node_modules（实物），而 desktop 重绑两步活（改清单+重建链接）可能长期只完成第一步。
- 防御纵深（v0.2.29）：①`_physical_plugin_roots(profiles_dir)` 实物扫描（lstat reparse 判 junction、islink 判 symlink——Windows junction 的 is_symlink() 为 False）并入清理保留判定，凡实物仍指向的旧根一律保留留痕；②`_dangling_plugin_links` 悬空巡检，seg["dangling_links"]+detail 显式告警（不让问题潜伏到重启）；③v0.2.27 已有的 rebind 三级兜底 + noop stale 守卫解决"第二步跑不成"。
- 通用教训：**删除判定必须核验实物引用，不能只信清单**；两步活的半程失败要有一致性巡检兜底（清单说 A、实物在 B 的状态必须显式暴露）。
- 客户端自救路径（桌面版自带 runtime 补跑第二步）：`& "$env:USERPROFILE\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe" "$env:USERPROFILE\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\pnpm\bin\pnpm.mjs" install --dir "$env:USERPROFILE\.dsh\profiles\desktop"`（EXIT=0 后完全退出重启桌面版）。
- dsh CLI 侧待转交：`cannot resolve profile bundle` 对 desktop profile 的修复建议不应指向会被硬拒的 `dsh plugin --profile desktop install`。
