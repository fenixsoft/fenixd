# 更新救援兜底

<!-- knowledge: capability=update-rescue-agent rev=1
     sources=spec/knowledge/_inbox/done/2026-11-28-update-mirror-source-select.md -->

机械更新编排失败面的「体系外」收口通道：编排内部再努力也无法覆盖的三态（swap 败时 dashboard 已停、编排被树杀、status 卡 running 通道楔死）由救援 agent 兜底修复。

## 规则

- **触发面成对**：编排 failed 收口点（编排进程还活着时自救申报）+ dashboard 常驻扫描线程（15min 周期，补扫编排被杀/卡死/NSSM 重启后的遗留面）。触发条件=failed 且本地版本与远端有差，或 running 停滞 >1h（判定口径与 apply_running_orphaned 同源：started_at 与 stages[-1].ts 较新者）；本地==远端（用户已手工解过）不触发。
- **派生形态必须熬过触发方退出**：任务书写文件（rescue-task-<ts>.md）→ 派生 dsh headless agent（danger-full-access），stdin=任务书文件、stdout=log；launcher 与 spawn_apply 同源断树形态（DETACHED|NEW_GROUP|NO_WINDOW|BREAKAWAY，close_fds=False 因要传句柄）——编排收口点派生时编排自己马上退，dashboard 触发时 NSSM 树杀随时可能来，派生体不依赖任何触发方存活。
- **防风暴三闸**：6h 同窗不重复 / 24h 最多 3 次 / apply 成功清零计数。总开关 `FENIX_RESCUE_DISABLE`（测试 conftest autouse 注入——否则测试触达失败面会真派生 dsh 进程）与 `update.enabled=false` 一并停。
- **任务书=实测修复手册的固化**：`.fenix/stop` 旗标停游离树（无提权，registry 盲区项目的唯一停机通道）→ 读 VERSION 判断是否已换装 → 父目录 cwd 直调 core.self_update_apply.main（绕 cwd 自锁）→ 删旗标自动拉起 → nssm start（唯一需人环节：UAC）→ desktop-rebind（500 假败须复测）→ 清理 → 终验。
- **兜底通道自身守卫**：频控状态与业务状态分文件（rescue-state.json ≠ status.json），互不污染回滚面；派生面所有异常吞掉只留日志——兜底通道自身的崩溃绝不能变成新的故障面。

## 代码锚点

- 救援引擎（触发判定、频控、任务书装配、派生 launcher）：`core/self_update_rescue.py`
- dashboard 常驻扫描线程接线：`core/dashboard/server.py`（start_rescue_watchdog）
- 测试总开关注入：`tests/conftest.py`（FENIX_RESCUE_DISABLE autouse）
- 守卫测试：`tests/test_self_update_rescue.py`

## 溯源

- 2026-11-28 2026-11-28-update-mirror-source-select（spec/knowledge/_inbox/done/2026-11-28-update-mirror-source-select.md） — 新建本能力页：折叠救援 agent 兜底通道设计（触发面成对、熬过触发方退出的派生形态、防风暴三闸与总开关、任务书修复序列、频控/业务状态分文件与异常吞噬守卫）
