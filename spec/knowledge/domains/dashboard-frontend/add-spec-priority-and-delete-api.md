<!-- knowledge: capability=add-spec-priority-and-delete-api rev=3 sources=spec/archive/2026-09-03-add-spec-context-menu,spec/archive/2026-11-27-add-spec-name-copy-menu,spec/knowledge/_inbox/done/orphan-spec-superseded-by-head-abandon-path.md -->

# SPEC 优先级写回与软删除 API

> 最后更新：2026-12-16 17:34 UTC+8

SPEC 优先级原子写回与软删除（状态移除 + 目录归档）两个后端端点，由 SPEC 列表行内交互（优先级列、操作菜单与弹窗）消费。

## 现行规则

- 优先级写回：`POST /api/spec-priority?project=<name>&spec=<name>`，JSON body `{"priority": <int>}`；服务端校验 1-9 整数后经 `state_machine.update_spec` 原子写回 priority 字段，返回 `{ok: true, priority: N}`；spec 不存在返回 404，非法值返回 400（含原因）且 STATE.md 不变。
- 软删除：`POST /api/spec-delete?project=<name>&spec=<name>` 执行两步——`state_machine.remove_spec` 读全部条目→剔除目标→原子写回；`spec/changes/<name>/` 整目录移动到 `spec/archive/<name>-<Unix秒>/`（archive 目录不存在则创建）。
- 一致性：任一步失败回滚 STATE.md 写入或返回 5xx 并保持数据一致；删除后 STATE.md 不含该条目且归档目录保有原目录全部文件。
- 幂等与冲突：SPEC 目录已缺失时仅移除 STATE.md 条目、响应仍 ok=true（幂等语义）；归档目标已存在同名时间戳目录时追加毫秒后缀重试移动，不丢数据。
- 删除不受状态门禁限制：任意 status（含 done、implementing、testing）可删。响应按在跑状态二分：无在跑 agent 同步执行返回 200 `{ok: true, archived: true, archive_path}`；有在跑 agent 走 202 异步受理（先停后删，见 [SPEC 删除先停在跑 Agent](../project-management/delete-stop-inflight-agents.md)），不以 409 拒绝。删除后 `/api/specs/<name>` 仍返回 200（文档与任务清单经归档目录回读，见 [SPEC 归档查询视图](dashboard-spec-archive.md)），活跃列表不再包含该名称。

## 溯源

- 史前复原 — 优先级写回与软删除后端 API 基线（`state_machine.remove_spec` 原子移除）
- 2026-09-03 add-spec-context-menu（spec/archive/2026-09-03-add-spec-context-menu） — 固化 /api/spec-priority 与 /api/spec-delete 契约：目录缺失幂等、归档时间戳冲突毫秒后缀重试、在飞 run 409 拒绝删除
- 2026-11-16 add-spec-name-copy-menu（spec/archive/2026-11-27-add-spec-name-copy-menu/） — 退役收口：角色句去 v1 行右键菜单锚定（该自绘菜单已随 v1 界面退役消失，端点契约不变）；补盖戳行
- 2026-12-16 orphan-spec-superseded-by-head-abandon-path（spec/knowledge/_inbox/done/orphan-spec-superseded-by-head-abandon-path.md） — 折叠实测契约：废除「在飞 run 409 拒绝删除」陈旧规则（已被先停后删异步受理取代），响应二分为同步 200 {ok, archived, archive_path} 与异步 202 受理，删除后详情仍 200 回读、活跃列表不再包含
