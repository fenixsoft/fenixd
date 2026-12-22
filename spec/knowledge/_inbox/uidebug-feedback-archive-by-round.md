# uidebug 批注按轮次归档（注册即归档）

- 域：ui-prototyping（fenix-ui-debug 界面调试批注环）
- 日期：2026-12-22

## 背景

fenix-ui-debug 会话目录 `<project>/.fenix/ui-debug/<session>/feedback.json` 是
面板「已提交意见」列表的唯一真相源，dashboard 每次 GET 都从磁盘读它。迭代闭环
`--round N+1` 重跑注册脚本时旧轮次批注不清退，列表跨轮累积、与新意见混列，
用户在第二轮看到第一轮的全部批注（2026-12-22 fenixd-website 文案批注会话反馈）。

## 结论（当前事实）

- `uidebug_serve.py` **注册即归档**：以 `--round N` 注册时，`round < N` 的批注迁出
  feedback.json 到同目录 `feedback.round-<r>.json`（`{"round": r, "feedback": [...]}`
  形态，条目字段不变；缺 id 条目补发 id），feedback.json 只留 `round >= N`；
  `before_round <= 1`（首轮）不动磁盘。
- `--archive` 不限轮次全部迁出：不带 `--url` 为归档专用模式（不探活 dashboard，
  `--session` 必填）；带 `--url` 则先全部归档再注册。收尾时用它归档最后一轮。
- 归档在 dashboard 探活之前落盘（与 session.json「先落盘再验证」同序），dashboard
  不存活（退出码 3）时归档已生效；重跑按 `_archive_key`（有 id 按 id，无 id 按规范化
  JSON 全文）去重合并，幂等。
- 归档先落盘再清源：归档写入抛错时源文件不受影响；崩溃窗口最坏是重复而非丢失。
- 归档文件损坏/形态不可并入时与 feedback.json 同口径改名隔离
  `<名>.corrupt-<stamp>.<pid>.<tid>.bak`，提示随返回 `note` 回流；源文件损坏且无
  可迁条目时同样隔离并带 note，不产生归档。
- 落盘实现单源 `core.dashboard.uidebug_io.archive_feedback(proto_dir, before_round)`，
  复用 `_mutate_feedback` 的两级锁（flock 伴生 `.lock` + 线程锁）、裸 list / dict
  形态保留与 409 拒绝（dict 不含 feedback 列表）。skill 脚本只编排与输出
  （JSON `archive` 字段：`count`/`rounds`/`files`/`remaining`/`note`）。
- 面板列表只剩当前轮；回看历史轮次读 `feedback.round-<N>.json`。
- fenix-prototype（原型批注 `/proto/`）通道不受影响，仍跨轮累积。

## 证据

- 实现：`core/dashboard/uidebug_io.py`（`archive_feedback` / `_merge_archive` /
  `feedback_round`）、`skills/fenix-ui-debug/scripts/uidebug_serve.py`（`--archive`、
  注册路径归档）、`skills/fenix-ui-debug/SKILL.md` §1/§3/§4。
- 测试：`tests/test_dashboard_uidebug_routes.py::TestArchiveFeedback`（10 例）与
  `TestServeScriptArchive`（4 例），`python3 -m pytest tests/test_dashboard_uidebug_routes.py`
  78 passed。
- 真实会话验证：fenixd-website `.fenix/ui-debug/website-text/`，`--round 2` 重跑后
  `feedback.round-1.json` 12 条、feedback.json 余 2 条 round 2，GET
  `/api/uidebug/fenixd-website/website-text/feedback` count=2。
