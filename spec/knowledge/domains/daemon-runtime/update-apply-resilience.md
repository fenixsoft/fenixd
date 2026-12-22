# 更新编排进程韧性

<!-- knowledge: capability=update-apply-resilience rev=1
     sources=spec/knowledge/_inbox/done/2026-11-28-update-mirror-source-select.md -->

一键更新分离编排进程在触发方死亡与平台差异下的存活设计：Windows 三重死亡通道的进程模型级隔离、瞬时触发方句柄移交、停机异步窗与状态孤儿豁免。

## 规则

- **Windows 三重死亡通道隔离**：编排进程必须进程模型级脱离一切联动杀面，三条通道逐一实证——① NSSM 树杀（AppKillProcessTree）：spawn_apply 走断树中间层，先 spawn 即退中间 python、由它直起编排，编排 PPID 指向死 PID，NSSM 的 toolhelp PPID 遍历断链（Application 日志 nssm 事件 1027 只命中主进程自身=断树生效铁证）；② spawn job 的 KILL_ON_JOB_CLOSE：job limit flags 加 `JOB_OBJECT_LIMIT_BREAKAWAY_OK` + launcher creationflags 加 `CREATE_BREAKAWAY_FROM_JOB`，编排脱离一切 job；③ 服务管理器配置不可依赖：AppKillProcessTree=0 正确设置后 NSSM 2.24 仍走树杀路径——进程模型上脱离才是唯一可靠防线，服务管理器配置只是纵深。
- **瞬时触发方 Job 句柄移交**：KILL_ON_JOB_CLOSE 的守护联动语义对「受理即退」的 CLI 触发方反向成立——触发方退出=句柄表销毁=Job 关=编排被秒杀（零日志、status 卡 running）。修法=`_attach_job(popen, keep_job_after_parent=False)`：assign 后 DuplicateHandle 把 job 句柄移交子进程自持（父→子移交），子进程自然退出时句柄关 Job 关、KILL 落已亡进程=空操作；两后端同构签名（linux 形参对齐接收并忽略）调用方免平台分支；瞬时触发方位点（spawn_apply）传 True，常驻服务方位点不传。Job 守护语义的正确形态取决于「父进程生命周期形态」，不是普适默认。
- **编排 cwd 与 import 面成对纪律**：编排进程 cwd=框架根父目录（Windows 禁止 rename 存活进程 CWD 所在目录，编排 CWD 占坑旧框架根则 swap 必败），同时 PYTHONPATH 注入框架根（`-m core.self_update_apply` 靠 CWD 找 `core` 包，cwd 变更后不注入即 ImportError、pid 秒死）。修「进程从哪里跑」必须同时回答「进程从哪里 import」；跨平台语义差异+隐式依赖叠加时单测 mock spawn 抓不住后半，只有真机端到端能暴露。
- **sc stop 异步窗**：sc stop 异步返回，STOP_PENDING 期间 dashboard python 进程仍在退出中，编排 stop ok 后立即 rename 旧根必败。停步须 `windows_service_wait_stopped`（sc query 轮询至 STATE=STOPPED、进程真退）+ 旧根 rename 0s/2s/4s 三次重试；定位方法=「基线 rename 四连实验」（编排死/服务停全部成功即无占坑者）把占坑者圈定到存活窗口内，再从 stop→swap 时间差推断异步停机未排空。
- **Windows 承载兜底纳管**：collect_hosted_targets 在 systemd 未命中时以 `windows_service_installed` + `windows_service_active` 兜底纳管（`sc query` rc==0 且输出含 RUNNING；STOP_PENDING 不含 RUNNING 子串无歧义）——「dashboard unit 为 systemd 专属承载」的假设对 NSSM/sc 承载的 Windows 客户端是换装杀手（旧服务不停则 rename 句柄锁必败）。停/起 unit 列表按 `pal.IS_WINDOWS` 分派 sc/systemd（pal.IS_WINDOWS 是平台分支唯一合法替身）；停/起面枚举 NSSM fenix-harness-* 服务（windows_list_services，`sc query state= all` 解析 SERVICE_NAME/STATE）——registry 盲区项目的僵尸服务树锁旧根由编排自身收编。
- **状态孤儿豁免**：「在飞拒绝」类守卫（409「更新编排已在进行中」）的拒绝依据若只有状态文件、无进程活性探针，必须配对设计「状态孤儿」的判定与豁免路径，否则任何进程硬杀面（秒杀/断电/kill -9）都把守卫变成永久死锁、更新通道楔死且 UI 无提示。判定 `apply_running_orphaned`：started_at 与 stages[-1].ts 较新者超 `APPLY_LOCK_STALE_S`（2h，与锁陈旧宽限同源同窗——锁面与状态面同一时刻窗解楔，两面不互相矛盾）判孤儿；spawn 双形态豁免（queued/running）；缺失/不可解析时间戳维持「不孤儿」（宁拒不误清，与 queued 口径一致）。状态 API 透 `apply_stale` 布尔（fresh/missing/终态均 False），UI running 卡提示可重触发。
- **诊断方法论**：编排「无声消失」优先查 Application 日志的 nssm 事件（不在 System）；死亡时刻与服务 stop 重合 ≠ NSSM 所杀——job close 联动同一时刻发生且不留事件；schtasks CLI 触发路径无 NSSM 卷入，是干净的对照实验面；制品形态 swap 保目录名稳定（fenix-harness-v0.2.5 目录内容换血），NSSM 指向与 dsh-bundle link 均不断。

## 代码锚点

- 断树 launcher/句柄移交/孤儿判定：`core/self_update_apply.py`（spawn_apply、_attach_job keep_job_after_parent、JOB_OBJECT_LIMIT_BREAKAWAY_OK + CREATE_BREAKAWAY_FROM_JOB、apply_running_orphaned）
- Windows 服务探测与等待：`core/systemd_hosting.py`（windows_service_installed、windows_service_active、windows_service_wait_stopped、windows_list_services）
- 守卫测试：`tests/test_self_update_apply.py`

## 溯源

- 2026-11-28 2026-11-28-update-mirror-source-select（spec/knowledge/_inbox/done/2026-11-28-update-mirror-source-select.md） — 新建本能力页：折叠 v0.2.2→v0.2.15 Windows 编排死亡通道实证（NSSM 树杀断树、KILL_ON_JOB_CLOSE 句柄移交与 breakaway、cwd/PYTHONPATH 双纪律、sc stop 异步窗、NSSM/sc 承载兜底纳管）与 running 状态孤儿豁免守卫设计结论
