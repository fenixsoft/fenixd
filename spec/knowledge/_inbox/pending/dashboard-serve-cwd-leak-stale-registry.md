# dashboard serve 进程 cwd 泄漏进验证沙箱 → 注册表陈旧内存副本误判裁决非法

## 背景

排查 evo-add-adjudication-choice-coverage-and-stale-nudge 升级件（b05a707957c9）人工裁决 400 时发现：`/api/alert-resolve` 报「choice_id 'revise_scenario_reverify' 为 spec 作用域动作，信号 'verify_env_blocked' 未注册裁决选项集」，但同进程外直调 `resolve_choice('revise_scenario_reverify', 'verify_env_blocked')` 解析成功（2026-12-05 验证，注册表 bucket 自 9ec65684d/3381c326a 起在位）。

## 根因

`fenix-dashboard.service`（WorkingDirectory=/root/fenix-harness）的 serve 进程在运行中被 `os.chdir` 进**另一项目树**（fenix-sdlc-evolution）的 verify 沙箱目录且未恢复：

```
/proc/<pid>/cwd -> /root/fenix-sdlc-evolution/.fenix/verify-snapshot/build-…/evaluation/sandboxes/evo-align-codefix-skip-reason-enum (deleted)
```

沙箱目录随后被框架清理（deleted），进程内已 import 的 `core.dashboard.data.adjudication_choices` 停在启动时刻的**陈旧内存副本**——不含后注册的裁决桶。前端快照（daemon 侧写入，含选项）与端点校验（dashboard 进程内旧注册表）口径分裂：下拉框显示选项、点执行必 400。同进程还伺服旧 dist 静态资源，前端修复也不生效。

同一排查还发现两个孤儿 dashboard 进程（`/bin/sh -c python3 bin/fenix_dashboard.py --serve --port 56945/48317`，非 systemd 管理，cwd 同为已删除沙箱），其中 56945 与 systemd 单元（缺省 8787，AGENTS.md frp 透传口）端口族混用，掩盖了「哪个进程是真相源」。

## 建议

1. dashboard serve 进程禁止长期性 `os.chdir`：需要按项目路径操作时用绝对路径参数或 `tempfile` 式临时 chdir + try/finally 恢复；serve 进程 cwd 即模块真相源锚点。
2. dashboard 启动时自检 `/proc/self/cwd` 与 WorkingDirectory 一致性，漂移即 ERROR 留痕（可附「verify 沙箱收尾须还原进程 cwd」）。
3. verify 沙箱编排收尾清点自家拉起的 dashboard 子进程（孤儿进程归因：cmdline 带 `--serve --port` 且 ppid 非 systemd）。
4. 部署修复后务必重启 serve 进程：Python 模块缓存使文件替换对长驻进程不可见，`systemctl restart fenix-dashboard` 才是生效边界。

## 佐证

- 2026-12-05 12:26 `systemctl restart fenix-dashboard.service` 后新进程（/root/fenix-harness cwd）同 payload 重试 `/api/alert-resolve` 即 `ok:true, marked:true`（修订重验全链路执行：成对落盘→计数 1/2→blocked→testing 显式豁免→重派 verifier）。
- 排除项：`update_spec` 的 flock 原子性、freeze_for_human 结构化判据、escalation.py FREEZE_ERROR_PREFIX 误用（另行修复）均与本现象无关。
